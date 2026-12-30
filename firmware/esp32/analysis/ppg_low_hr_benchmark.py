"""Evaluate the fixed two-threshold PPG baseline at 53–70 BPM."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

import numpy as np

from bidmc_ppg_benchmark import (
    DATASET,
    DEVELOPMENT,
    TEST,
    monitor_reference,
    prepare_pleth,
    read_checksums,
    read_format16,
    read_record,
    reference_for_window,
    subject_id,
)
from ppg_peak_check import EDGE_SECONDS, plt
from ppg_periodicity_benchmark import REASONS, display_bpm, number, table
from ppg_quality_check import QualityResult, WINDOW_SECONDS, evaluate_window, two_threshold_peaks


LOW_BPM = 53
HIGH_BPM = 70
SUPPLEMENT_BELOW_BPM = 56
PTT_DATASET = "https://physionet.org/content/pulse-transit-time-ppg/1.1.0/"


@dataclass(frozen=True)
class Window:
    record: str
    subject: str
    start_s: int
    ref_bpm: float
    result: QualityResult


def verified_bytes(path, checksums):
    content = path.read_bytes()
    if sha256(content).hexdigest() != checksums.get(path.name):
        raise ValueError(f"SHA-256 mismatch for {path.name}")
    return content


def evaluate_pleth(pleth, start, end, sample_rate):
    prepared = prepare_pleth(pleth, start, end, sample_rate)
    return evaluate_window(prepared, two_threshold_peaks)


def load_bidmc_windows(directory):
    checksums = read_checksums(directory)
    names = {n: f"bidmc{n:02d}" for n in range(1, 54)}
    subjects = {
        n: subject_id(verified_bytes(directory / f"{name}.hea", checksums).decode("ascii"), name)
        for n, name in names.items()
    }
    used = {subjects[n] for n in (*DEVELOPMENT, *TEST)}
    considered = 0
    screened = 0
    windows = []
    for n, name in names.items():
        if subjects[n] in used:
            continue
        considered += 1
        rate, numerics, _ = read_format16(directory, name + "n", checksums)
        if rate != 1:
            raise ValueError(f"Expected 1 Hz BIDMC reference in {name}")
        heart_rate = numerics["HR"]
        candidate_starts = []
        for start in range(0, len(heart_rate) - WINDOW_SECONDS, WINDOW_SECONDS):
            bpm = monitor_reference(heart_rate, start, start + WINDOW_SECONDS)
            if bpm is not None and LOW_BPM <= round(bpm, 1) <= HIGH_BPM:
                candidate_starts.append(start)
        screened += len(candidate_starts)
        if not candidate_starts:
            continue
        record = read_record(directory, n, checksums)
        for start in candidate_starts:
            end = start + WINDOW_SECONDS
            reference = reference_for_window(record, start, end)
            if reference is None:
                continue
            result = evaluate_pleth(record.pleth[start * 125:end * 125], start, end, 125)
            windows.append(Window(name, record.subject, start, reference, result))
    return windows, considered, screened


def sitting_record(directory, name, checksums):
    header = verified_bytes(directory / f"{name}.hea", checksums).decode("ascii")
    rows = [line.split() for line in header.splitlines() if line.strip() and not line.startswith("#")]
    record, channels, rate, frames = rows[0]
    channels, rate, frames = int(channels), int(rate), int(frames)
    specs = rows[1:]
    if record != name or rate != 500 or len(specs) != channels:
        raise ValueError(f"Unexpected PTT header in {name}")
    words = np.frombuffer(verified_bytes(directory / f"{name}.atr", checksums), dtype="<u2")
    # All sitting annotations in this release are MIT-format normal R peaks.
    if not len(words) or words[-1] != 0 or np.any((words[:-1] >> 10) != 1):
        raise ValueError(f"Unexpected PTT ECG annotations in {name}")
    peak_samples = np.cumsum(words[:-1] & 0x3FF, dtype=np.int64)
    if np.any(np.diff(peak_samples) <= 0) or np.any(peak_samples >= frames):
        raise ValueError(f"Invalid ECG peak times in {name}")
    return specs, rate, frames, peak_samples / rate


def ptt_pleth(directory, name, specs, frames, checksums):
    if any(spec[0] != f"{name}.dat" or spec[1] != "212" for spec in specs):
        raise ValueError(f"Expected interleaved WFDB format 212 in {name}")
    column = next(n for n, spec in enumerate(specs) if spec[8] == "pleth_2")
    body = verified_bytes(directory / f"{name}.dat", checksums)
    packed = np.frombuffer(body, dtype=np.uint8).astype(np.int16).reshape(-1, 3)
    unpacked = np.empty(2 * len(packed), dtype=np.int16)
    unpacked[::2] = packed[:, 0] | ((packed[:, 1] & 0x0F) << 8)
    unpacked[1::2] = packed[:, 2] | ((packed[:, 1] & 0xF0) << 4)
    if len(unpacked) != frames * len(specs):
        raise ValueError(f"Unexpected PTT waveform length in {name}")
    raw = ((unpacked ^ 0x800) - 0x800).reshape(frames, len(specs))[:, column]
    spec = specs[column]
    if raw[0] != int(spec[5]):
        raise ValueError(f"Unexpected first ADC sample in {name} pleth_2")
    gain, _, baseline = spec[2].split("/", 1)[0].partition("(")
    origin = int(baseline.rstrip(")")) if baseline else int(spec[4])
    pleth = (raw.astype(float) - origin) / float(gain)
    pleth[raw == -2048] = np.nan
    return pleth


def load_ptt_windows(directory):
    checksums = read_checksums(directory)
    windows = []
    for pid in range(1, 23):
        name = f"s{pid}_sit"
        specs, rate, frames, peaks = sitting_record(directory, name, checksums)
        candidates = []
        for start in range(0, frames // rate - WINDOW_SECONDS + 1, WINDOW_SECONDS):
            end = start + WINDOW_SECONDS
            inside = peaks[(peaks >= start + EDGE_SECONDS) & (peaks < end - EDGE_SECONDS)]
            if len(inside) < 2 or inside[-1] - inside[0] < 25:
                continue
            ref = float(60 / np.median(np.diff(inside)))
            if LOW_BPM <= round(ref, 1) < SUPPLEMENT_BELOW_BPM:
                candidates.append((start, ref))
        if not candidates:
            continue
        pleth = ptt_pleth(directory, name, specs, frames, checksums)
        for start, reference in candidates:
            end = start + WINDOW_SECONDS
            result = evaluate_pleth(pleth[start * rate:end * rate], start, end, rate)
            windows.append(Window(name, str(pid), start, reference, result))
    return windows


def summarize(label, windows):
    errors = [abs(case.result.accepted_spectral_bpm - case.ref_bpm) for case in windows if case.result.accepted_spectral_bpm is not None]
    refs = [case.ref_bpm for case in windows]
    return [
        label,
        str(len({case.subject for case in windows})),
        f"{len(errors)}/{len(windows)}",
        f"{number(100 * len(errors) / len(windows))}%" if windows else "—",
        f"{number(min(refs))}–{number(max(refs))}" if refs else "—",
        number(np.mean(errors) if errors else None, 2),
        number(max(errors) if errors else None, 2),
        str(sum(error > 10 for error in errors)),
    ]


def write_report(path, bidmc, ptt, considered, screened, records_dir, ptt_dir):
    columns = ["Nhóm", "Chủ thể", "Xuất/Tổng", "Độ phủ", "Dải ECG", "MAE", "Lệch lớn nhất", "Lệch >10"]
    lines = [
        "KIỂM THỬ PHƯƠNG ÁN A Ở DẢI 53–70 BPM",
        "Cửa sổ 30 giây không chồng lấp, PPG đưa về 100 Hz, bỏ một giây ở mỗi mép lọc.",
        "Giữ bộ chọn đỉnh hai ngưỡng và tiêu chí chất lượng của phương án A.",
        "Cửa sổ được chọn theo tham chiếu ECG, làm tròn 0,1 BPM để xác định ranh giới.",
        "BIDMC dùng trung vị HR từ ECG của monitor và loại chủ thể đã dùng trong hai tập trước.",
        f"Sàng lọc {considered} bản ghi BIDMC mới, {screened} cửa sổ có HR trong dải trước kiểm tra ECG.",
        "PTT v1.1.0 bổ sung 53 đến dưới 56 BPM bằng các bản ghi ngồi yên và kênh đầu ngón pleth_2.",
        "BPM tham chiếu PTT tính từ trung vị khoảng giữa các đỉnh R ECG đã chú thích.",
        "Hai nhóm dùng nguồn tham chiếu khác nhau và được chấm riêng.",
        "",
        "KẾT QUẢ THEO NGUỒN DỮ LIỆU",
        table(columns, [summarize("BIDMC", bidmc), summarize("PTT", ptt)]),
        "",
        "KẾT QUẢ TỪNG BẢN GHI",
    ]
    for label, cases in (("BIDMC", bidmc), ("PTT", ptt)):
        rows = [summarize(name, [case for case in cases if case.record == name])
                for name in sorted({case.record for case in cases})]
        if rows:
            lines.append(table(columns, rows))
        reasons = Counter(reason for case in cases for reason in case.result.reasons)
        reason_counts = ", ".join(f"{REASONS.get(reason, reason)} ({count})"
                                  for reason, count in reasons.most_common())
        if reason_counts:
            lines.append(f"{label}  Lý do giữ BPM gồm {reason_counts}.")
        else:
            lines.append(f"{label}  0 cửa sổ bị giữ BPM.")
    lines += [
        "",
        "KẾT QUẢ TỪNG CỬA SỔ",
        table(["Nguồn", "Bản ghi", "Từ giây", "ECG", "Phổ PPG", "Khoảng đỉnh", "BPM xuất", "Lý do giữ"], [
            [label, case.record, str(case.start_s), number(case.ref_bpm, 2),
             number(case.result.spectral_candidate_bpm, 2), number(case.result.interval_candidate_bpm, 2),
             display_bpm(case.result), ", ".join(REASONS.get(reason, reason) for reason in case.result.reasons)]
            for label, cases in (("BIDMC", bidmc), ("PTT", ptt)) for case in cases
        ]),
        "",
        "NGUỒN VÀ LỆNH CHẠY LẠI",
        DATASET + "  DOI 10.13026/C2208R, ODC-By 1.0.",
        PTT_DATASET + "  DOI 10.13026/jpan-6n92, ODbL 1.0.",
        f'python -B "{Path(__file__).resolve()}" --records-dir "{records_dir.resolve()}" '
        f'--ptt-dir "{ptt_dir.resolve()}" --output-dir "{path.parent.resolve()}"',
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def save_figure(path, bidmc, ptt):
    plt.rcParams.update({"font.family": ["Times New Roman", "DejaVu Sans"], "font.size": 12})
    fig, (a, b) = plt.subplots(1, 2, figsize=(12, 5.4), layout="constrained")
    fig.suptitle("Phương án A trong dải 53–70 BPM", fontsize=21, fontweight="bold")
    lo, hi = 50, 82
    a.plot([lo, hi], [lo, hi], linestyle="--", color=".55", lw=1)
    for label, cases, marker in (("BIDMC", bidmc, "o"), ("PTT", ptt, "^")):
        points = [(case.ref_bpm, case.result.accepted_spectral_bpm) for case in cases if case.result.accepted_spectral_bpm is not None]
        if points:
            x, y = np.asarray(points).T
            a.scatter(x, y, label=label, marker=marker, color="black", alpha=.55)
    a.set(xlabel="BPM từ ECG", ylabel="BPM xuất từ PPG")
    a.set_title("Các cửa sổ được xuất BPM", loc="left", fontweight="bold")
    a.legend(frameon=False)

    names = sorted({case.record for case in (*bidmc, *ptt)})
    by_record = [[case for case in (*bidmc, *ptt) if case.record == name] for name in names]
    accepted = [sum(case.result.accepted_spectral_bpm is not None for case in cases) for cases in by_record]
    coverage = [100 * count / len(cases) for count, cases in zip(accepted, by_record)]
    bars = b.bar(names, coverage, color=[".22" if name.startswith("bidmc") else ".6" for name in names])
    b.bar_label(bars, labels=[f"{count}/{len(cases)}" for count, cases in zip(accepted, by_record)], padding=4)
    b.axhline(80, color=".35", ls="--", lw=.8)
    b.set(ylim=(0, 113), ylabel="Cửa sổ xuất BPM (%)")
    b.tick_params(axis="x", labelrotation=20)
    b.set_title("Độ phủ theo bản ghi", loc="left", fontweight="bold")
    for axis in (a, b):
        axis.spines[["top", "right"]].set_visible(False)
        axis.grid(alpha=.2)
        axis.set_axisbelow(True)
    fig.savefig(path, dpi=150, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records-dir", type=Path, required=True)
    parser.add_argument("--ptt-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    bidmc, considered, screened = load_bidmc_windows(args.records_dir)
    ptt = load_ptt_windows(args.ptt_dir)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    report = args.output_dir / "ppg_low_hr_report.txt"
    figure = args.output_dir / "ppg_low_hr_benchmark.png"
    write_report(report, bidmc, ptt, considered, screened, args.records_dir, args.ptt_dir)
    save_figure(figure, bidmc, ptt)
    print(report.resolve())
    print(figure.resolve())


if __name__ == "__main__":
    main()
