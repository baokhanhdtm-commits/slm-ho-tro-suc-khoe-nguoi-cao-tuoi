"""Replay fixed PPG cases and compare peak detection with an experimental periodicity check."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np

from ppg_peak_check import SAMPLE_HZ, plt, read_ppg_log
from ppg_periodicity import (
    MAX_PERIOD_DEVIATION,
    MIN_AGREEING_SEGMENTS,
    MIN_AUTOCORRELATION,
    SEGMENT_COUNT,
    Periodicity,
    evaluate_periodicity,
)
from ppg_quality_check import (
    MAX_BPM_DISAGREEMENT,
    MAX_INTERVAL_DEVIATION,
    MIN_REGULAR_INTERVAL_FRACTION,
    WINDOW_SECONDS,
    QualityResult,
    evaluate_window,
    prepare_window,
    two_threshold_peaks,
)


METHODS = ("A", "B", "C")
REASONS = {
    "ir_peak_intervals_irregular": "khoảng đỉnh thiếu đều",
    "spectral_and_interval_bpm_disagree": "phổ và khoảng đỉnh lệch nhau",
    "lack_of_ir_period_consensus": "thiếu đồng thuận chu kỳ giữa các đoạn",
    "segment_period_disagrees_with_spectrum": "chu kỳ theo đoạn lệch phổ",
    "unstable_raw_contact_in_window": "mất tiếp xúc trong cửa sổ",
}


@dataclass(frozen=True)
class Case:
    name: str
    source: str
    reference_bpm: float | None
    results: tuple[QualityResult, QualityResult, QualityResult]
    periodicity: Periodicity


def compare_case(name, source, samples, metadata, reference_bpm):
    return compare_window(name, source, prepare_window(samples, metadata), reference_bpm)


def compare_window(name, source, window, reference_bpm):
    legacy = evaluate_window(window, two_threshold_peaks)
    prominent = evaluate_window(window)
    checked, periodicity = evaluate_periodicity(window, prominent)
    return Case(name, source, reference_bpm, (legacy, prominent, checked), periodicity)


def load_real_cases(manifest):
    cases = []
    for entry in json.loads(manifest.read_text(encoding="utf-8")):
        path = manifest.parent / entry["log"]
        samples, metadata = read_ppg_log(path)
        cases.append(compare_case(entry["id"], path.name, samples, metadata, entry["watch_bpm"]))
    if not cases:
        raise ValueError("The log manifest must contain at least one case.")
    return cases


def synthetic_cases():
    release_ms = 35000
    time = np.arange(36 * SAMPLE_HZ) / SAMPLE_HZ
    ticks = np.rint(1000 * time).astype(int)
    metadata = {"contact_start_ms": "0", "finger_release_ms": str(release_ms)}
    steady_56 = 320 * np.sin(2 * np.pi * 56 / 60 * time)
    steady_80 = np.sin(2 * np.pi * 80 / 60 * time)

    phase = (72 / 60 * time) % 1
    primary = np.exp(-0.5 * ((phase - 0.23) / 0.065) ** 2)
    secondary = 0.55 * np.exp(-0.5 * ((phase - 0.58) / 0.060) ** 2)
    double_crest = 500 * (1 + 0.8 * np.cos(2 * np.pi * 0.17 * time)) * (primary + secondary)

    # Align the simulated change to the middle of the analyzed 30 s window.
    slow_phase = 56 / 60 * time
    after_middle = np.maximum(time - 19.9, 0)
    small_rate_change = 320 * np.sin(2 * np.pi * (slow_phase + (64 - 56) / 60 * after_middle))
    large_rate_change = 320 * np.sin(2 * np.pi * (slow_phase + (69 - 56) / 60 * after_middle))
    brief_noise = np.clip((time - 13) / 0.4, 0, 1) * np.clip((20 - time) / 0.4, 0, 1)
    interrupted = steady_56 - 50000 * ((time >= 15) & (time < 15.2))

    for name, description, reference, ir in (
        ("S01", "Nhịp đều 56 BPM", 56, steady_56),
        ("S02", "72 BPM, biên độ thay đổi và có đỉnh phụ", 72, double_crest),
        ("S03", "56 BPM, dao động 80 BPM mạnh trong một đoạn", 56, steady_56 + 1050 * brief_noise * steady_80),
        ("S04", "56 BPM, mất tiếp xúc 0,2 giây", 56, interrupted),
        ("S05", "Nhịp đổi từ 56 sang 64 BPM", None, small_rate_change),
        ("S06", "56 BPM cộng dao động 80 BPM mạnh xuyên suốt", 56, 0.15 * steady_56 + 650 * steady_80),
        ("S07", "Nhịp đổi từ 56 sang 69 BPM", None, large_rate_change),
    ):
        counts = 120000 + np.rint(ir).astype(int)
        counts[ticks >= release_ms] = 1000
        samples = np.column_stack((ticks, counts, counts))
        yield compare_case(name, description, samples, metadata, reference)


def number(value, places=1):
    return "—" if value is None else f"{value:.{places}f}".replace(".", ",")


def percent(value):
    return number(None if value is None else 100 * value)


def display_bpm(result):
    return "null" if result.accepted_spectral_bpm is None else number(result.accepted_spectral_bpm)


def table(headers, rows):
    columns = list(zip(headers, *rows))
    widths = [max(map(len, column)) for column in columns]
    return "\n".join(
        " | ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
        for row in [headers, *rows]
    )


def focus_case(cases):
    return max(
        cases,
        key=lambda case: -1 if case.results[1].spectral_candidate_bpm is None else
        abs(case.results[1].spectral_candidate_bpm - case.reference_bpm),
    )


def report_text(real_cases, simulated, manifest, output_dir):
    real_rows = []
    for case in real_cases:
        old, new, _ = case.results
        real_rows.append([
            case.name, number(case.reference_bpm), number(new.spectral_candidate_bpm),
            number(old.interval_candidate_bpm) + " / " + number(new.interval_candidate_bpm),
            percent(old.regular_interval_fraction) + " / " + percent(new.regular_interval_fraction),
            f"{len(case.periodicity.agreeing_segments)}/{SEGMENT_COUNT}",
            number(case.periodicity.consensus_bpm),
            *map(display_bpm, case.results),
        ])

    summary = []
    for index, method in enumerate(METHODS):
        errors = [
            abs(case.results[index].accepted_spectral_bpm - case.reference_bpm) for case in real_cases
            if case.results[index].accepted_spectral_bpm is not None
        ]
        summary.append([
            method, f"{len(errors)}/{len(real_cases)}",
            number(float(np.mean(errors)) if errors else None),
        ])

    case = focus_case(real_cases)
    segment_rows = [
        [str(i), f"{number(seg.start_s, 2)}–{number(seg.end_s, 2)}",
         number(seg.period_s, 2), number(seg.correlation, 2),
         number(60 / seg.period_s if seg.period_s is not None else None)]
        for i, seg in enumerate(case.periodicity.segments, 1)
    ]
    lines = [
        "KIỂM TRA HỒI CỨU ĐỘ LẶP PPG MAX30102",
        "A dùng bộ chọn hai ngưỡng. B dùng độ nổi bật. C bổ sung kiểm tra lặp vào B.",
        f"Ba phương án dùng cùng cửa sổ tiếp xúc ổn định {WINDOW_SECONDS} giây và cùng phổ IR.",
        f"Ngưỡng cũ gồm {percent(MIN_REGULAR_INTERVAL_FRACTION)}% khoảng đỉnh nằm trong "
        f"±{percent(MAX_INTERVAL_DEVIATION)}% quanh trung vị và chênh lệch với phổ "
        f"tối đa {number(MAX_BPM_DISAGREEMENT)} BPM.",
        f"C yêu cầu ít nhất {MIN_AGREEING_SEGMENTS}/{SEGMENT_COUNT} đoạn có r ≥ "
        f"{number(MIN_AUTOCORRELATION, 2)}, chu kỳ trong ±{percent(MAX_PERIOD_DEVIATION)}% "
        f"quanh trung vị nhóm và BPM đồng thuận cách phổ tối đa {number(MAX_BPM_DISAGREEMENT)} BPM.",
        "BPM đồng hồ dùng sau khi tính. Đây là đối chiếu hồi cứu trên các lượt đã thu.",
        "",
        "LOG THẬT VÀ GIÁ TRỊ ỨNG VIÊN",
        table(["Mã", "Đồng hồ", "Phổ IR", "Khoảng đỉnh A/B", "Độ đều A/B (%)", "Đồng thuận",
               "BPM đồng thuận", "Xuất A", "Xuất B", "Xuất C"], real_rows),
        "",
        "TỶ LỆ XUẤT VÀ SAI SỐ CỦA BPM ĐÃ XUẤT",
        table(["Phương án", "Xuất/Tổng lượt", "MAE so với đồng hồ (BPM)"], summary),
        "Dấu — ở cột MAE biểu thị phương án không xuất được BPM nào.",
        "",
        f"CHI TIẾT CÁC ĐOẠN Ở {case.name}",
        table(["Đoạn", "Thời gian (s)", "Chu kỳ (s)", "r", "BPM ứng viên"], segment_rows),
        "",
        "DỮ LIỆU MÔ PHỎNG",
        table(["Mã", "Tình huống", "BPM gốc", "Xuất A", "Xuất B", "Xuất C", "Đồng thuận",
               "BPM đồng thuận"], [
            [item.name, item.source, number(item.reference_bpm), *map(display_bpm, item.results),
             f"{len(item.periodicity.agreeing_segments)}/{SEGMENT_COUNT}",
             number(item.periodicity.consensus_bpm)] for item in simulated
        ]),
        "",
        "MỐC LỌC VÀ LÝ DO THEO TỪNG PHƯƠNG ÁN",
    ]
    for item in [*real_cases, *simulated]:
        result = item.results[1]
        lines.append(f"{item.name}  {item.source}")
        if result.window_start_ms is not None:
            contact_end = "theo mốc nhấc ngón" if result.contact_transition_ms is None else (
                f"{result.contact_transition_ms} ms"
            )
            lines.append(f"  Cửa sổ [{result.window_start_ms}, {result.window_end_ms}) ms. "
                         f"Mốc đổi tiếp xúc {contact_end}. "
                         f"Mẫu trùng dấu thời gian {result.duplicate_timestamps}.")
        for method, outcome in zip(METHODS, item.results):
            reasons = ", ".join(REASONS.get(reason, reason) for reason in outcome.reasons)
            verdict = reasons if reasons else f"xuất {number(outcome.accepted_spectral_bpm)} BPM"
            lines.append(f"  {method}  {verdict}")
    supported = sum(item.periodicity.consensus_bpm is not None for item in real_cases)
    extra_reasons = sum(item.results[2].reasons != item.results[1].reasons for item in real_cases)
    interference = next(item for item in simulated if item.name == "S06")
    lines += [
        "",
        "KẾT LUẬN THỬ NGHIỆM",
        f"Có {supported}/{len(real_cases)} lượt thật đủ đồng thuận theo đoạn. "
        f"C bổ sung lý do kiểm tra ở {extra_reasons}/{len(real_cases)} lượt.",
        f"Tỷ lệ xuất trên log thật chuyển từ {summary[1][1]} ở B sang {summary[2][1]} ở C.",
        f"Trong ca S06, C xuất {display_bpm(interference.results[2])} với nhịp gốc 56 BPM "
        "và dao động 80 BPM mạnh lặp xuyên suốt.",
        "Dùng phép kiểm tra độ lặp như công cụ chẩn đoán IR. Xác nhận khả năng xác định "
        "BPM tin cậy cần dữ liệu đo mới có tín hiệu mạch rõ và thiết bị tham chiếu.",
        "",
        "LỆNH CHẠY LẠI TRONG POWERSHELL",
        f'python -B "{Path(__file__).resolve()}" --manifest "{manifest.resolve()}" '
        f'--output-dir "{output_dir.resolve()}"',
    ]
    return "\n".join(lines) + "\n"


def save_figure(real_cases, output):
    plt.rcParams.update({
        "font.family": ["Times New Roman", "DejaVu Sans"],
        "font.size": 13,
        "axes.spines.top": False,
        "axes.spines.right": False,
    })
    case = focus_case(real_cases)
    fig, (a, b) = plt.subplots(1, 2, figsize=(12.5, 5.8), layout="constrained")
    fig.suptitle("Kiểm tra độ lặp IR trước khi xuất BPM", fontsize=21, fontweight="bold")

    a.axhline(MIN_AUTOCORRELATION, color="black", ls="--", lw=0.8, label="Ngưỡng r = 0,40")
    a.axvline(case.reference_bpm, color="0.4", ls=":", label=f"Đồng hồ {number(case.reference_bpm)} BPM")
    if case.results[1].spectral_candidate_bpm is not None:
        whole = case.results[1].spectral_candidate_bpm
        a.axvline(whole, color="black", ls="-.", label=f"Phổ toàn cửa sổ {number(whole)} BPM")
    for index, segment in enumerate(case.periodicity.segments, 1):
        if segment.period_s is not None:
            bpm = 60 / segment.period_s
            a.scatter(bpm, segment.correlation, color="black", zorder=3)
            a.annotate(f"Đoạn {index}", (bpm, segment.correlation),
                       xytext=(5, 5), textcoords="offset points", fontsize=11)
    a.set(xlim=(39, 130), ylim=(0, 1.0), xlabel="Chu kỳ quy đổi (BPM)",
          ylabel="Hệ số tự tương quan")
    a.set_title(f"Chu kỳ ứng viên theo đoạn ở {case.name}", loc="left", fontweight="bold")
    a.legend(frameon=False, loc="upper right", fontsize=10)
    a.grid(alpha=0.2)

    accepted = [sum(item.results[i].accepted_spectral_bpm is not None for item in real_cases) for i in range(3)]
    bars = b.bar(METHODS, accepted, color=["0.23", "0.45", "0.65"], width=0.5)
    b.bar_label(bars, labels=[f"{value}/{len(real_cases)}" for value in accepted], padding=5)
    b.set(ylim=(0, len(real_cases) + 0.7), ylabel="Số lượt được xuất BPM",
          xlabel="A hai ngưỡng   B độ nổi bật   C thêm kiểm tra lặp")
    b.set_title("Kết quả trên log thật", loc="left", fontweight="bold")
    b.yaxis.grid(alpha=0.22)
    b.set_axisbelow(True)
    fig.savefig(output, dpi=150, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path, help="JSON list of log names and watch readings")
    parser.add_argument("--output-dir", required=True, type=Path, help="Directory for the text report and figure")
    args = parser.parse_args()
    real = load_real_cases(args.manifest)
    simulated = list(synthetic_cases())
    args.output_dir.mkdir(parents=True, exist_ok=True)
    report = args.output_dir / "ppg_periodicity_report.txt"
    report.write_text(report_text(real, simulated, args.manifest, args.output_dir), encoding="utf-8")
    figure = args.output_dir / "ppg_periodicity_benchmark.png"
    save_figure(real, figure)
    print(report.resolve())
    print(figure.resolve())


if __name__ == "__main__":
    main()
