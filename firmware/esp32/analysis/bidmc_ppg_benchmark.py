"""Evaluate the existing PPG estimators against ECG-derived HR in a fixed BIDMC split."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re

import numpy as np
from scipy.signal import resample_poly

from ppg_peak_check import EDGE_SECONDS, SAMPLE_HZ, filter_ppg, plt
from ppg_periodicity_benchmark import METHODS, REASONS, compare_window, display_bpm, number, table
from ppg_quality_check import PreparedPPGWindow, QualityResult, WINDOW_SECONDS


# Draw record IDs with seed 42 and replace overlapping subjects with seed 43.
# The split is finalized using header metadata before examining any BPM scores.
DEVELOPMENT = (2, 8, 16, 18, 41, 48)
TEST = (4, 15, 17, 27, 35, 44)
MIN_REFERENCE_COVERAGE = 0.80
MIN_DEVELOPMENT_OUTPUT_COVERAGE = 0.80
MAX_DEVELOPMENT_MAE = 5.0
LARGE_ERROR_BPM = 10.0
DATASET = "https://physionet.org/content/bidmc/1.0.0/"
DATASET_DOI = "https://doi.org/10.13026/C2208R"


def read_checksums(directory):
    checksums = {}
    for line in (directory / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        digest, name = line.split(maxsplit=1)
        checksums[name.removeprefix("*").removeprefix("./")] = digest.lower()
    return checksums


def read_format16(directory, name, checksums):
    header_path = directory / f"{name}.hea"
    data_path = directory / f"{name}.dat"
    header_bytes = header_path.read_bytes()
    data_bytes = data_path.read_bytes()
    for path, content in ((header_path, header_bytes), (data_path, data_bytes)):
        if sha256(content).hexdigest() != checksums.get(path.name):
            raise ValueError(f"BIDMC SHA-256 mismatch for {path.name}")

    header = header_bytes.decode("ascii")
    lines = [line.split() for line in header.splitlines() if line.strip() and not line.startswith("#")]
    record, channels, rate, frames = lines[0]
    channels, rate, frames = int(channels), int(rate), int(frames)
    specs = lines[1:]
    if record != name or len(specs) != channels:
        raise ValueError(f"Unexpected record header for {name}")
    if any(spec[0] != data_path.name or spec[1] != "16" for spec in specs):
        raise ValueError(f"{name} must use one interleaved WFDB format 16 file")
    if len(data_bytes) != 2 * frames * channels:
        raise ValueError(f"Unexpected waveform length for {name}")

    digital = np.frombuffer(data_bytes, dtype="<i2").reshape(frames, channels)
    signals = {}
    for column, spec in enumerate(specs):
        if digital[0, column] != int(spec[5]):
            raise ValueError(f"Unexpected initial ADC sample for {name} channel {column}")
        gain_fields = spec[2].split("/", 1)[0]
        gain, _, baseline = gain_fields.partition("(")
        baseline = int(baseline.rstrip(")")) if baseline else int(spec[4])
        physical = (digital[:, column].astype(float) - baseline) / float(gain)
        physical[digital[:, column] == -32768] = np.nan
        signals[" ".join(spec[8:]).rstrip(",").upper()] = physical
    return rate, signals, header


@dataclass(frozen=True)
class Record:
    name: str
    subject: str
    pleth: np.ndarray
    ecg: np.ndarray
    heart_rate: np.ndarray


def subject_id(header, name):
    match = re.search(r"/matched/(s\d+)/", header)
    if not match:
        raise ValueError(f"Missing BIDMC subject ID in {name}")
    return match[1]


def read_record(directory, number_id, checksums):
    name = f"bidmc{number_id:02d}"
    waveform_rate, waveform, header = read_format16(directory, name, checksums)
    reference_rate, units, _ = read_format16(directory, name + "n", checksums)
    if (waveform_rate, reference_rate) != (125, 1):
        raise ValueError(f"Expected BIDMC rates of 125 Hz and 1 Hz for {name}")
    if abs(len(waveform["PLETH"]) / waveform_rate - len(units["HR"])) > 1:
        raise ValueError(f"Waveform and reference have different durations for {name}")
    return Record(name, subject_id(header, name), waveform["PLETH"], waveform["II"], units["HR"])


def monitor_reference(heart_rate, start, end):
    # Align the 1 Hz ECG-derived monitor values to the PPG region after edge trim.
    active = slice(start + EDGE_SECONDS, end - EDGE_SECONDS)
    heart_rate = heart_rate[active]
    valid_hr = np.isfinite(heart_rate) & (heart_rate > 0)
    required = np.ceil(MIN_REFERENCE_COVERAGE * (active.stop - active.start))
    if np.count_nonzero(valid_hr) < required:
        return None
    return float(np.median(heart_rate[valid_hr]))


def reference_for_window(record, start, end):
    reference = monitor_reference(record.heart_rate, start, end)
    ecg = record.ecg[(start + EDGE_SECONDS) * 125:(end - EDGE_SECONDS) * 125]
    if reference is None or np.mean(np.isfinite(ecg)) < MIN_REFERENCE_COVERAGE:
        return None
    if np.ptp(ecg[np.isfinite(ecg)]) == 0:
        return None
    return reference


def prepare_pleth(pleth, start, end, sample_rate=125):
    timing = {"window_start_ms": 1000 * start, "window_end_ms": 1000 * end}
    if not np.all(np.isfinite(pleth)):
        return QualityResult(reasons=("missing_pleth",), **timing)
    if np.ptp(pleth) == 0:
        return QualityResult(reasons=("flat_pleth",), **timing)

    # BIDMC contains a single monitor PPG waveform, so acquisition quality
    # here comes from available samples rather than MAX30102 release markers.
    resampled = resample_poly(pleth, SAMPLE_HZ, sample_rate, padtype="line")
    time = np.arange(len(resampled)) / SAMPLE_HZ
    time, filtered = filter_ppg(time, resampled[:, None])
    valid = (time >= time[0] + EDGE_SECONDS) & (time < time[-1] - EDGE_SECONDS)
    return PreparedPPGWindow(time, filtered[:, 0], valid, QualityResult(**timing))


def evaluate_records(records):
    for record in records:
        duration_s = len(record.pleth) // 125
        for start in range(0, duration_s - WINDOW_SECONDS + 1, WINDOW_SECONDS):
            end = start + WINDOW_SECONDS
            reference = reference_for_window(record, start, end)
            window = prepare_pleth(record.pleth[start * 125:end * 125], start, end)
            yield compare_window(f"{record.name} {start:03d}–{end:03d} s", record.name, window, reference)


@dataclass(frozen=True)
class Metrics:
    accepted: int
    eligible: int
    mae: float | None
    large_errors: int

    @property
    def coverage(self):
        return self.accepted / self.eligible if self.eligible else 0.0


def summarize(cases, method):
    eligible = [case for case in cases if case.reference_bpm is not None]
    errors = [
        abs(case.results[method].accepted_spectral_bpm - case.reference_bpm) for case in eligible
        if case.results[method].accepted_spectral_bpm is not None
    ]
    mae = float(np.mean(errors)) if errors else None
    return Metrics(len(errors), len(eligible), mae, sum(error > LARGE_ERROR_BPM for error in errors))


def select_on_development(cases):
    metrics = [summarize(cases, i) for i in range(len(METHODS))]
    eligible = [
        i for i, item in enumerate(metrics)
        if item.coverage >= MIN_DEVELOPMENT_OUTPUT_COVERAGE
        and item.mae is not None and item.mae <= MAX_DEVELOPMENT_MAE
    ]
    return min(eligible, key=lambda i: (-metrics[i].coverage, metrics[i].mae), default=None)


def make_report(development, test, chosen, records_dir, output_dir):
    lines = [
        "ĐỐI CHIẾU BPM TRÊN BIDMC PPG VÀ ECG",
        "Nguồn " + DATASET,
        "DOI " + DATASET_DOI,
        "Giấy phép ODC-By 1.0. Văn bản giấy phép nằm trong thư mục records.",
        "A dùng bộ chọn đỉnh hai ngưỡng. B dùng độ nổi bật. C thêm kiểm tra lặp vào B.",
        "Dùng cửa sổ PPG 30 giây không chồng lấp, đổi từ 125 Hz sang 100 Hz và dùng bộ lọc của đồ án.",
        "BPM tham chiếu là trung vị HR do monitor suy ra từ ECG, cùng đoạn bỏ mép lọc một giây mỗi đầu.",
        "Một cửa sổ được chấm khi có ít nhất 80% mốc HR hợp lệ và ECG đủ mẫu.",
        "Đây là đánh giá thuật toán trên PPG của BIDMC. Phần kiểm tra tiếp xúc Red/IR dùng cho MAX30102.",
        "Hai tập tách theo bản ghi và chủ thể. ID chọn bằng seed 42, thay ba bản ghi trùng chủ thể bằng seed 43.",
        "Tập phát triển dùng các bản ghi " + ", ".join(f"bidmc{item:02d}" for item in DEVELOPMENT) + ".",
        "Tập kiểm thử dùng các bản ghi " + ", ".join(f"bidmc{item:02d}" for item in TEST) + ".",
        "Chọn phương án trên tập phát triển khi độ phủ ≥ 80%, MAE ≤ 5 BPM. Nếu nhiều phương án đạt, ưu tiên độ phủ cao.",
        "",
        "KẾT QUẢ THEO TẬP",
    ]
    rows = []
    for label, cases in (("Phát triển", development), ("Kiểm thử", test)):
        refs = [case.reference_bpm for case in cases if case.reference_bpm is not None]
        for i, method in enumerate(METHODS):
            metrics = summarize(cases, i)
            rows.append([label, method, f"{metrics.accepted}/{metrics.eligible}",
                         f"{number(100 * metrics.coverage)}%", number(metrics.mae), str(metrics.large_errors)])
        ref_range = f"{number(min(refs))}–{number(max(refs))} BPM" if refs else "—"
        lines.append(f"{label} có {len(cases)} cửa sổ. HR tham chiếu từ {ref_range}. "
                     f"{len(cases) - len(refs)} cửa sổ thiếu tham chiếu.")
    lines.append(table(["Tập", "Cách", "Xuất/đủ tham chiếu", "Độ phủ",
                        "MAE (BPM)", "|Lệch| > 10 BPM"], rows))
    if chosen is not None:
        result = summarize(test, chosen)
        lines.append(f"Phương án khóa trước kiểm thử là {METHODS[chosen]}. Trên tập kiểm thử, "
                     f"độ phủ {number(100 * result.coverage)}% và MAE {number(result.mae)} BPM.")
    else:
        lines.append("Các phương án hiện tại đều dưới tiêu chí chọn cấu hình trên tập phát triển. "
                     "Bảng kiểm thử ghi kết quả của từng phương án đã định trước.")
    equal_outputs = sum(case.results[0].accepted_spectral_bpm == case.results[1].accepted_spectral_bpm for case in test)
    lines.append(f"A và B cho cùng quyết định và cùng BPM đầu ra ở {equal_outputs}/{len(test)} cửa sổ kiểm thử.")
    lines += ["", "LÝ DO GIỮ BPM TRÊN TẬP KIỂM THỬ"]
    for index, method in enumerate(METHODS):
        reasons = Counter(reason for case in test if case.reference_bpm is not None
                          for reason in case.results[index].reasons)
        details = ", ".join(f"{REASONS.get(reason, reason)} ({count})"
                            for reason, count in reasons.most_common())
        lines.append(f"{method}  {details or '0 lượt bị giữ'}")
    mismatched = [case for case in test if "segment_period_disagrees_with_spectrum" in case.results[2].reasons]
    doubled_periods = sum(
        1.8 <= case.results[2].spectral_candidate_bpm / case.periodicity.consensus_bpm <= 2.2
        for case in mismatched
    )
    lines.append(f"Trong {len(mismatched)} cửa sổ C báo lệch phổ, {doubled_periods} cửa sổ có chu kỳ "
                 "đồng thuận dài khoảng 1,8–2,2 lần chu kỳ từ phổ.")
    lines += ["", "KẾT QUẢ TỪNG CỬA SỔ"]
    for label, cases in (("Phát triển", development), ("Kiểm thử", test)):
        lines.append(label)
        lines.append(table(["Bản ghi và khoảng thời gian", "HR ECG", "Phổ PPG", "A", "B", "C", "Đồng thuận C"], [
            [case.name, number(case.reference_bpm), number(case.results[1].spectral_candidate_bpm),
             *map(display_bpm, case.results), f"{len(case.periodicity.agreeing_segments)}/4"]
            for case in cases
        ]))
    lines += [
        "",
        "LỆNH CHẠY LẠI NGOẠI TUYẾN TRONG POWERSHELL",
        f'python -B "{Path(__file__).resolve()}" --records-dir "{records_dir.resolve()}" '
        f'--output-dir "{output_dir.resolve()}"',
    ]
    return "\n".join(lines) + "\n"


def save_figure(development, test, chosen, output):
    plt.rcParams.update({"font.family": ["Times New Roman", "DejaVu Sans"], "font.size": 13})
    fig, (a, b) = plt.subplots(1, 2, figsize=(11.8, 5.5), layout="constrained")
    fig.suptitle("Đối chiếu BPM từ PPG với tham chiếu ECG trên BIDMC", fontsize=19, fontweight="bold")
    x = np.arange(len(METHODS))
    width = .34
    for offset, cases, label, color in (
        (-width / 2, development, "Phát triển", "0.3"), (width / 2, test, "Kiểm thử", "0.68"),
    ):
        metrics = [summarize(cases, i) for i in x]
        bars = a.bar(x + offset, [100 * row.coverage for row in metrics], width, label=label, color=color)
        a.bar_label(bars, labels=[f"{row.accepted}/{row.eligible}" for row in metrics], fontsize=10, padding=3)
    a.set(xticks=x, xticklabels=METHODS, ylabel="Cửa sổ xuất BPM (%)", ylim=(0, 109))
    a.axhline(100 * MIN_DEVELOPMENT_OUTPUT_COVERAGE, color="black", ls="--", lw=.75)
    a.legend(frameon=False, loc="upper right", fontsize=11)
    a.set_title("Độ phủ trên hai tập", fontweight="bold")

    method = chosen if chosen is not None else 0
    pairs = [(case.reference_bpm, case.results[method].accepted_spectral_bpm) for case in test
             if case.reference_bpm is not None and case.results[method].accepted_spectral_bpm is not None]
    if pairs:
        ref, pulse = np.asarray(pairs).T
        low, high = min(ref.min(), pulse.min()) - 5, max(ref.max(), pulse.max()) + 5
        b.plot([low, high], [low, high], color="0.45", ls="--", lw=1)
        b.scatter(ref, pulse, color="black", alpha=.55, s=20)
        b.set(xlim=(low, high), ylim=(low, high))
    else:
        b.text(.5, .5, "0 cửa sổ hợp lệ", transform=b.transAxes, ha="center")
    b.set(xlabel="HR tham chiếu từ ECG (BPM)", ylabel="BPM xuất từ PPG")
    b.set_title(f"Tập kiểm thử · Phương án {METHODS[method]}", fontweight="bold")
    for ax in (a, b):
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(alpha=.2)
        ax.set_axisbelow(True)
    fig.savefig(output, dpi=150, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    checksums = read_checksums(args.records_dir)

    development = [read_record(args.records_dir, n, checksums) for n in DEVELOPMENT]
    test = [read_record(args.records_dir, n, checksums) for n in TEST]
    if len({record.subject for record in development + test}) != len(development + test):
        raise ValueError("BIDMC split must use twelve distinct subjects")
    development_cases = list(evaluate_records(development))
    chosen = select_on_development(development_cases)
    test_cases = list(evaluate_records(test))

    args.output_dir.mkdir(parents=True, exist_ok=True)
    report = args.output_dir / "bidmc_bpm_report.txt"
    report.write_text(make_report(development_cases, test_cases, chosen,
                                  args.records_dir, args.output_dir), encoding="utf-8")
    figure = args.output_dir / "bidmc_bpm_benchmark.png"
    save_figure(development_cases, test_cases, chosen, figure)
    print(report.resolve())
    print(figure.resolve())


if __name__ == "__main__":
    main()
