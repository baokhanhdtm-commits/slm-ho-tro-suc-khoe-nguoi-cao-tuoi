"""Audit ECG references and tune the reported BPM while preserving the baseline quality check."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np
from scipy.signal import periodogram

from bidmc_ppg_benchmark import DEVELOPMENT, TEST, prepare_pleth, read_checksums
from ppg_ecg_audit import load_xqrs, read_audit_record, review_windows, save_audit, verify_window_reference
from ppg_low_hr_benchmark import PTT_DATASET, ptt_pleth, sitting_record
from ppg_peak_check import EDGE_SECONDS, FFT_BAND_HZ, SAMPLE_HZ, read_ppg_log
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import (
    WINDOW_SECONDS, evaluate_window, prepare_window, two_threshold_peaks,
)


# All eligible unused sitting subjects identified using only ECG annotations.
PTT_TEST = (1, 3, 7, 10, 11, 12, 13, 16, 19)
PTT_DEVELOPMENT = (9, 14)
LOW_HR_BIDMC = (13, 23, 36, 45)
METHODS = {
    "A": "Phổ IR của phương án A",
    "interval": "Trung vị khoảng giữa các đỉnh",
    "refined": "Nội suy đỉnh phổ",
    "combined": "Trung bình BPM khoảng đỉnh và phổ nội suy",
}
MIN_COVERAGE = 0.80
MAX_MAE = 5.0
MAX_LARGE_ERROR = 10.0


@dataclass(frozen=True)
class Case:
    source: str
    record: str
    subject: str
    start_s: int | None
    reference_bpm: float
    estimates: dict
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Metrics:
    accepted: int
    total: int
    mae: float | None
    max_error: float | None
    subject_mae: float | None
    above_five: int
    above_ten: int

    @property
    def coverage(self):
        return self.accepted / self.total if self.total else 0


def refined_spectral_bpm(trace):
    frequencies, power = periodogram(trace, SAMPLE_HZ, window="hann", nfft=max(len(trace), 4096))
    band = np.flatnonzero((frequencies >= FFT_BAND_HZ[0]) & (frequencies <= FFT_BAND_HZ[1]))
    peak = band[np.argmax(power[band])]
    if peak in (band[0], band[-1]):
        return float(60 * frequencies[peak])

    left, center, right = np.log(np.maximum(power[peak - 1:peak + 2], np.finfo(float).tiny))
    curvature = left - 2 * center + right
    offset = np.clip(0.5 * (left - right) / curvature, -0.5, 0.5) if curvature < 0 else 0
    return float(60 * (frequencies[peak] + offset * (frequencies[1] - frequencies[0])))


def estimate(prepared, methods):
    baseline = evaluate_window(prepared, two_threshold_peaks)
    if baseline.bpm is None:
        return dict.fromkeys(methods), baseline.reasons

    candidates = {"A": baseline.accepted_spectral_bpm, "interval": baseline.bpm}
    if "refined" in methods or "combined" in methods:
        refined = refined_spectral_bpm(prepared.trace[prepared.valid])
        candidates["refined"] = refined
        candidates["combined"] = (refined + baseline.interval_candidate_bpm) / 2
    return {method: candidates[method] for method in methods}, ()


def in_range(reference):
    return 53 <= round(reference, 1) <= 70


def from_bidmc(records):
    cases = []
    excluded = 0
    for name, signals, monitor, peaks in records.values():
        for start in range(0, len(signals["PLETH"]) // 125 - WINDOW_SECONDS + 1, WINDOW_SECONDS):
            end = start + WINDOW_SECONDS
            reference = verify_window_reference(peaks, start, end)
            if reference is None:
                reference_hr = monitor[start + EDGE_SECONDS:end - EDGE_SECONDS]
                valid = np.isfinite(reference_hr) & (reference_hr > 0)
                excluded += int(np.any(valid) and in_range(float(np.median(reference_hr[valid]))))
                continue
            if not in_range(reference.bpm):
                continue
            prepared = prepare_pleth(signals["PLETH"][start * 125:end * 125], start, end)
            values, reasons = estimate(prepared, METHODS)
            cases.append(Case("BIDMC", name, name, start, reference.bpm, values, reasons))
    return cases, excluded


def from_ptt(directory, subjects, methods):
    checksums = read_checksums(directory)
    cases = []
    for subject in subjects:
        name = f"s{subject}_sit"
        specs, rate, frames, peaks = sitting_record(directory, name, checksums)
        windows = []
        for start in range(0, frames // rate - WINDOW_SECONDS + 1, WINDOW_SECONDS):
            end = start + WINDOW_SECONDS
            reference = verify_window_reference(peaks, start, end)
            if reference is not None and in_range(reference.bpm):
                windows.append((start, reference.bpm))
        if not windows:
            continue
        pleth = ptt_pleth(directory, name, specs, frames, checksums)
        for start, bpm in windows:
            end = start + WINDOW_SECONDS
            prepared = prepare_pleth(pleth[start * rate:end * rate], start, end, rate)
            values, reasons = estimate(prepared, methods)
            cases.append(Case("PTT", name, name, start, bpm, values, reasons))
    return cases


def from_max30102(manifest, methods):
    cases = []
    for row in json.loads(manifest.read_text(encoding="utf-8")):
        samples, metadata = read_ppg_log(manifest.parent / row["log"])
        values, reasons = estimate(prepare_window(samples, metadata), methods)
        cases.append(Case("MAX30102", row["id"], "MAX30102", None, row["watch_bpm"], values, reasons))
    return cases


def metrics(cases, method):
    accepted = [case for case in cases if case.estimates[method] is not None]
    errors = [abs(case.estimates[method] - case.reference_bpm) for case in accepted]
    by_person = {}
    for case, error in zip(accepted, errors):
        by_person.setdefault(case.subject, []).append(error)
    return Metrics(
        len(accepted), len(cases),
        float(np.mean(errors)) if errors else None,
        max(errors) if errors else None,
        float(np.mean([np.mean(values) for values in by_person.values()])) if by_person else None,
        sum(error > 5 for error in errors), sum(error > MAX_LARGE_ERROR for error in errors),
    )


def choose_candidate(cases):
    baseline = metrics(cases, "A")
    candidates = []
    for method in METHODS:
        if method == "A":
            continue
        result = metrics(cases, method)
        if (
            result.coverage >= MIN_COVERAGE
            and result.mae is not None and result.mae <= MAX_MAE
            and result.mae < baseline.mae and result.subject_mae <= baseline.subject_mae
            and result.above_ten <= baseline.above_ten
        ):
            candidates.append((result.mae, result.subject_mae, method))
    return min(candidates)[2] if candidates else None


def summary_row(label, method, result):
    return [
        label, METHODS[method], f"{result.accepted}/{result.total}", f"{number(result.coverage * 100)}%",
        number(result.mae, 3), number(result.subject_mae, 3), number(result.max_error, 3),
        str(result.above_five), str(result.above_ten),
    ]


def render_report(development, heldout, max_rows, excluded, candidate, views, output, command):
    methods = ("A", candidate) if candidate else ("A",)
    headings = ["Nhóm", "Cách tính BPM", "Xuất/Tổng", "Độ phủ", "MAE", "MAE theo người",
                "Lệch lớn nhất", "Lệch >5", "Lệch >10"]
    summaries = [
        summary_row(label, method, metrics(cases, method))
        for label, cases, options in (
            ("Phát triển chung", development, METHODS),
            ("Phát triển BIDMC", [case for case in development if case.source == "BIDMC"], METHODS),
            ("Phát triển PTT", [case for case in development if case.source == "PTT"], METHODS),
            ("PTT mới", heldout, methods), ("MAX30102", max_rows, methods),
        )
        for method in options
    ]
    ranges = [case.reference_bpm for case in heldout]
    final_method = methods[-1]
    a = metrics(heldout, "A")
    tuned = metrics(heldout, final_method)
    improved = candidate is not None and (
        tuned.coverage >= MIN_COVERAGE and tuned.mae is not None and tuned.mae <= MAX_MAE
        and tuned.mae < a.mae and tuned.subject_mae <= a.subject_mae
        and tuned.above_ten <= a.above_ten
    )
    lines = [
        "GIẢM SAI LỆCH BPM VỚI THAM CHIẾU TỪ ĐỈNH R ECG",
        "A dùng bộ chọn hai ngưỡng và xuất đỉnh phổ. Các biến thể chỉ đổi công thức đầu ra.",
        "Phổ nội suy dùng ba điểm quanh đỉnh đã chọn. Phương án trung bình cho hai nguồn trọng số bằng nhau.",
        "Cửa sổ, bộ lọc, số đỉnh tối thiểu và tiêu chí giữ BPM đều giống A.",
        "BIDMC phát triển dùng trung vị khoảng R–R có đồng thuận ít nhất hai chuyển đạo theo XQRS.",
        f"Có {excluded} cửa sổ BIDMC có HR monitor trong dải bị loại khỏi chấm do tham chiếu R–R chưa đủ.",
        "PTT dùng trung vị khoảng R–R từ đỉnh ECG đã chú thích. MAX30102 đối chiếu riêng với đồng hồ.",
        "Chọn biến thể trên tập phát triển với độ phủ ≥80%, MAE ≤5 BPM, MAE chung giảm, "
        "MAE theo người và số lỗi >10 BPM không tăng.",
        "MAE và các sai số chỉ tính cho cửa sổ xuất được BPM. MAE theo người cho mỗi người một trọng số.",
        "Hai phương án xuất BPM trên cùng cửa sổ, nên MAE trên tập giao trùng với MAE theo cửa sổ.",
        "",
        "RÀ CỬA SỔ LỆCH LỚN",
    ]
    for case in views:
        lines.append(f"{case.name}, {case.start} s · monitor {number(case.monitor_bpm)} BPM · "
                     f"R–R {number(case.ecg_reference.bpm)} BPM · A {number(case.result.accepted_spectral_bpm)} BPM.")
    lines += [
        "",
        "KẾT QUẢ",
        table(headings, summaries),
        f"PTT mới gồm {len({case.subject for case in heldout})} người, {len(heldout)} cửa sổ, "
        f"ECG từ {number(min(ranges), 2)} đến {number(max(ranges), 2)} BPM.",
        (
            f"Cấu hình khóa trước kiểm thử dùng {METHODS[candidate].lower()}."
            if candidate else "Phương án A được giữ sau khi chấm tập phát triển."
        ),
        "Bản sửa đạt tiêu chí ở tập kiểm thử." if improved else "Phương án A vẫn là mốc ở tập kiểm thử.",
        "",
        "PTT KIỂM THỬ THEO TỪNG NGƯỜI",
        table(headings, [
            summary_row(record, method, metrics([c for c in heldout if c.record == record], method))
            for record in sorted({case.record for case in heldout}) for method in methods
        ]),
        "",
        "KẾT QUẢ THEO TỪNG CỬA SỔ",
    ]
    for label, cases, options in (
        ("Phát triển", development, tuple(METHODS)),
        ("PTT kiểm thử", heldout, methods), ("MAX30102", max_rows, methods),
    ):
        lines.append(label)
        lines.append(table(["Nguồn", "Bản ghi", "Từ giây", "Ref (BPM)", *options, "Lý do giữ"], [
            [case.source, case.record, str(case.start_s) if case.start_s is not None else "—",
             number(case.reference_bpm, 2), *[number(case.estimates[method], 3) for method in options],
             ", ".join(case.reasons)] for case in cases
        ]))
    lines += ["", "NGUỒN VÀ LỆNH CHẠY LẠI", "https://physionet.org/content/bidmc/1.0.0/", PTT_DATASET, command]
    (output / "bpm_tuning_report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records-dir", type=Path, required=True)
    parser.add_argument("--ptt-dir", type=Path, required=True)
    parser.add_argument("--max-manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)
    detector = load_xqrs(output / "deps")
    checksums = read_checksums(args.records_dir)
    records = {n: read_audit_record(args.records_dir, n, checksums, detector)
               for n in (*DEVELOPMENT, *TEST, *LOW_HR_BIDMC)}
    views = list(review_windows(records))
    save_audit(views, output)
    bidmc, excluded = from_bidmc(records)
    development = [*bidmc, *from_ptt(args.ptt_dir, PTT_DEVELOPMENT, METHODS)]
    chosen = choose_candidate(development)
    (output / "locked_configuration.json").write_text(json.dumps({
        "baseline": "two_threshold", "candidate": chosen, "window_seconds": WINDOW_SECONDS,
        "ptt_development": PTT_DEVELOPMENT, "ptt_holdout": PTT_TEST,
        "quality_gate": "unchanged_from_A", "reference_range_bpm": [53, 70],
    }, indent=2) + "\n", encoding="utf-8")
    methods = ("A", chosen) if chosen else ("A",)
    heldout = from_ptt(args.ptt_dir, PTT_TEST, methods)
    max_rows = from_max30102(args.max_manifest, methods)
    assert len(heldout) == 51 and len({case.subject for case in heldout}) == 9
    assert {case.subject for case in heldout}.isdisjoint(case.subject for case in development)
    command = (
        f'python -B "{Path(__file__).resolve()}" --records-dir "{args.records_dir.resolve()}" '
        f'--ptt-dir "{args.ptt_dir.resolve()}" --max-manifest "{args.max_manifest.resolve()}" '
        f'--output-dir "{output.resolve()}"'
    )
    render_report(development, heldout, max_rows, excluded, chosen, views, output, command)
    print(f"Locked candidate: {chosen}")
    print(output.resolve() / "bpm_tuning_report.txt")


if __name__ == "__main__":
    main()
