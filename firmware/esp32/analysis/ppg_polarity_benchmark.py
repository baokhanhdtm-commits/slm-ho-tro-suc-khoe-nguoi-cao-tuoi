"""Replay fixed IR polarities on MAX30102 logs and paired PPG–ECG records."""

import argparse
from collections import Counter
from dataclasses import asdict, replace
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import numpy as np

from bidmc_ppg_benchmark import prepare_pleth, read_checksums
from ppg_ablation import (
    MSPTD_NAME, PTT_HOLDOUT, PTT_PREVIOUS, V0_NEGATIVE, Trial, beat_counts,
    evaluate_trial, metrics, run_msptd,
)
from ppg_acquisition_audit import audit_channels
from ppg_ecg_audit import ECG_HZ, load_xqrs, read_audit_record, verify_window_reference
from ppg_low_hr_benchmark import ptt_pleth, sitting_record
from ppg_peak_check import EDGE_SECONDS, SAMPLE_HZ, prominent_peaks, read_ppg_log
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import (
    WINDOW_SECONDS, PreparedPPGWindow, evaluate_window, negative_two_threshold_peaks,
    prepare_window, two_threshold_peaks,
)


METHODS = ("V0", V0_NEGATIVE, MSPTD_NAME)
WINDOW_SAMPLES = WINDOW_SECONDS * SAMPLE_HZ
HALF_RATE = (0.45, 0.55)
DOUBLE_RATE = (1.8, 2.2)
DETECTORS = {"V0": two_threshold_peaks, V0_NEGATIVE: negative_two_threshold_peaks}


def transport(path):
    sequence, states, ticks, diag = [], [], [], []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split(",")
        try:
            if fields[0] == "RAW" and len(fields) == 17:
                sequence.append(int(fields[1]))
                if fields[4] == "1":
                    ticks.append(int(fields[5]))
            elif fields[0] == "STATE" and len(fields) == 10:
                states.append([int(fields[2]), *map(int, fields[-3:])])
            elif fields[0] == "PPG_DIAG" and len(fields) >= 11:
                diag.append([int(fields[2], 16), *map(int, fields[3:11])])
        except ValueError:
            continue
    gaps = np.diff(sequence)
    return {
        "missing_raw_rows": int(np.sum(gaps[gaps > 1] - 1)),
        "nonincreasing_seq": int(np.count_nonzero(gaps <= 0)),
        "max_ppg_gap_ms": int(np.max(np.diff(ticks), initial=0)),
        "state_ppg_io_error_rows": sum(row[0] == 2 for row in states),
        "max_counters": np.max(np.asarray(states)[:, 1:], axis=0).tolist() if states else None,
        "ppg_diag": {
            "counter_change": [end - start for start, end in zip(diag[0][1:5], diag[-1][1:5])],
            "max_pending": max(row[8] for row in diag),
            "max_fifo_overflow_count": max(row[7] for row in diag),
        } if diag else None,
    }


def read_logs(manifest, entries=None):
    if entries is None:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    trials, links = [], []
    for entry in entries:
        path = manifest.parent / entry["log"]
        samples, metadata = read_ppg_log(path)
        ir = prepare_window(samples, metadata)
        red = prepare_window(samples, metadata, channel="red")
        if not isinstance(red, PreparedPPGWindow):
            red = None
        reference = entry.get("watch_bpm")
        if "watch_readings" in entry:
            acquisition = ir.acquisition if isinstance(ir, PreparedPPGWindow) else ir
            start = int(metadata.get("contact_start_ms", 0))
            left, right = acquisition.window_start_ms, acquisition.window_end_ms
            readings = [r["bpm"] for r in entry["watch_readings"]
                        if left is not None and right is not None
                        and left <= start + 1000 * r["elapsed_s"] < right]
            reference = float(np.median(readings)) if readings else None
        trials.append(Trial(entry["id"], ir, red, reference, ()))
        original = path.with_name(metadata.get("source_log", path.name))
        links.append({"analysis_log": path.name, "capture_log": original.name,
                      "transport": transport(original), "analysis_transport": transport(path),
                      "watch_readings": entry.get("watch_readings", [])})
    return trials, links, audit_channels(entries, trials, manifest.parent)


def calibrate_delays(pleth, rate, ecg_times, bounds):
    window = prepare_pleth(pleth[:WINDOW_SECONDS * rate], 0, WINDOW_SECONDS, rate)
    peaks = ecg_times[(ecg_times >= 2) & (ecg_times < 27)]
    failures = {method: None for method in METHODS}
    if not isinstance(window, PreparedPPGWindow) or len(peaks) < 8:
        return failures
    offsets = np.arange(round(bounds[0] * SAMPLE_HZ), round(bounds[1] * SAMPLE_HZ) + 1)
    indices = np.rint(peaks * SAMPLE_HZ).astype(int)
    template = np.median(window.trace[indices[:, None] + offsets], axis=0)
    peak, trough = np.argmax(template), np.argmin(template)

    def interior_delay(index):
        return float(offsets[index] / SAMPLE_HZ) if 0 < index < len(offsets) - 1 else None

    return {"V0": interior_delay(peak), V0_NEGATIVE: interior_delay(trough),
            MSPTD_NAME: interior_delay(peak)}


def ecg_windows(name, pleth, rate, ecg_times, bounds, bpm_range=None):
    delays = calibrate_delays(pleth, rate, ecg_times, bounds)
    trials = []
    for start in range(WINDOW_SECONDS, len(pleth) // rate - WINDOW_SECONDS + 1, WINDOW_SECONDS):
        end = start + WINDOW_SECONDS
        reference = verify_window_reference(ecg_times, start, end)
        if reference is None:
            continue
        if bpm_range is not None and not bpm_range[0] <= round(reference.bpm, 1) <= bpm_range[1]:
            continue
        ir = prepare_pleth(pleth[start * rate:end * rate], start, end, rate)
        trials.append(Trial(f"{name}/{start}", ir, None, reference.bpm, ()))
    event_regions = {}
    for trial in trials:
        start = int(trial.name.rsplit("/", 1)[1])
        left, right = EDGE_SECONDS, WINDOW_SECONDS - EDGE_SECONDS
        for method, delay in delays.items():
            if delay is None:
                continue
            times = ecg_times + delay - start
            event_regions[trial.name, method] = ((left, right, times[(times >= left) & (times < right)]),)
    return trials, delays, event_regions


def read_ecg_sets(ecg_root):
    ptt_dir = ecg_root / "ptt_records"
    bidmc_dir = ecg_root / "records"
    checksums = read_checksums(ptt_dir)
    records = []
    for group, subjects, bpm_range in (("ptt_new", PTT_HOLDOUT, None), ("ptt_prior_53_70", PTT_PREVIOUS, (53, 70))):
        for subject in subjects:
            name = f"s{subject}_sit"
            specs, rate, frames, ecg = sitting_record(ptt_dir, name, checksums)
            pleth = ptt_pleth(ptt_dir, name, specs, frames, checksums)
            records.append((group, name, *ecg_windows(name, pleth, rate, ecg, (-0.10, 0.60), bpm_range)))

    checksums = read_checksums(bidmc_dir)
    detector = load_xqrs(ecg_root / "bpm_tuning" / "deps")
    for path in sorted(bidmc_dir.glob("bidmc*.dat")):
        if re.fullmatch(r"bidmc\d{2}", path.stem) is None:
            continue
        name, waveforms, _, ecg = read_audit_record(bidmc_dir, int(path.stem[-2:]), checksums, detector)
        records.append(("bidmc_local", name, *ecg_windows(name, waveforms["PLETH"], ECG_HZ, ecg, (-0.40, 0.60))))
    return records


def harm_label(estimate, reference):
    if estimate is None or reference is None:
        return None
    ratio = estimate / reference
    if HALF_RATE[0] <= ratio <= HALF_RATE[1]:
        return "half"
    if DOUBLE_RATE[0] <= ratio <= DOUBLE_RATE[1]:
        return "double"
    return None


def summary(group, trials, results):
    rows = []
    for method in METHODS:
        result = results[method]
        labels = Counter(harm_label(result[t.name].bpm, t.reference) for t in trials)
        values = metrics(trials, result, results["V0"])
        reference_count = sum(t.reference is not None and result[t.name].bpm is not None for t in trials)
        # Use the nominal post-edge timeline as a common denominator. Cases
        # rejected before filtering contribute zero seconds to both estimates.
        cover = 100 * sum(row.covered_samples for row in result.values()) / (len(trials) * (WINDOW_SAMPLES - 2 * EDGE_SECONDS * SAMPLE_HZ))
        rows.append([method, values[0], number(cover, 1), str(reference_count), *values[2:6],
                     str(labels["half"]), str(labels["double"]), values[-1]])
    return [group, table(["Phương án", "Có BPM", "Phủ %", "N có sai số", "MAE", "RMSE", ">5", ">10", "½", "2×", "N giao | MAE V0 → mới"], rows)]


def grade_beats(records, results):
    rows = []
    for group, name, trials, delays, regions in records:
        for method, lag in delays.items():
            if lag is None or not trials:
                rows.append([group, name, method, number(lag, 3), "0", "—", "—", "—"])
                continue
            counts = [beat_counts(replace(t, beat_regions=regions[t.name, method]), results[group][method][t.name])
                      for t in trials]
            tp, fp, fn = np.sum(counts, axis=0)
            rows.append([group, name, method, number(lag, 3), str(tp + fn), str(tp), str(fp), str(fn)])
    return table(["Tập", "Bản ghi", "Phương án", "Độ lệch (s)", "Nhịp ECG", "TP", "FP", "FN"], rows)


def write_benchmark(output, groups, max_diagnostics, ecg_records, results):
    lines = [
        "ĐỐI CHIẾU CỰC TÍNH PPG VỚI CÙNG TIÊU CHÍ CHẤT LƯỢNG",
        "- V0-Negative chỉ đảo IR tại đầu vào bộ chọn hai ngưỡng. Phổ vẫn tính trên IR gốc đã lọc. Các phương án cố định trước khi đối chiếu BPM.",
        "- Độ phủ là số giây thuộc nhóm cửa sổ được giữ trên tổng thời gian danh định 28 giây/lượt. Với MSPTD, cửa sổ đồng thuận dưới 15 giây vẫn tính độ phủ dù không xuất BPM theo lượt.",
        "- MAE và RMSE tính trên các lượt có đầu ra và số tham chiếu. Cột cuối dùng các lượt mà cả V0 và phương án tương ứng đều xuất BPM.",
        "- Cờ ½ và 2× dùng tỷ số ước lượng/tham chiếu thuộc 0,45–0,55 và 1,8–2,2. Chỉ kiểm tra trên các đầu ra có tham chiếu.",
        "- PTT dùng ECG đã chú thích. BIDMC dùng XQRS đồng thuận ít nhất hai chuyển đạo. Các cửa sổ từ giây 30 có ECG đủ điều kiện được chấm.",
        "- So đỉnh với ECG theo dung sai 150 ms, hiệu chỉnh riêng đỉnh dương và đáy âm trên 30 giây đầu mỗi bản ghi. Cực trị chạm biên tìm kiếm được bỏ khỏi đánh giá từng nhịp. BPM tham chiếu tính từ khoảng R–R và dùng chung cho cả ba phương án.",
    ]
    records = []
    harmonics = []
    for group, trials in groups.items():
        lines.extend(["", *summary(group, trials, results[group])])
        max_group = max_diagnostics.get(group)
        for index, trial in enumerate(trials):
            row = {"group": group, "trial": trial.name, "reference_bpm": trial.reference}
            if max_group is not None:
                row.update(max_group[0][index])
            for method in METHODS:
                result = results[group][method][trial.name]
                bpm = result.bpm
                row[method] = {"bpm": bpm, "coverage_s": result.covered_samples / SAMPLE_HZ,
                               "peaks": result.peaks.tolist()}
                if method in DETECTORS:
                    row[method]["quality"] = asdict(evaluate_window(trial.ir, DETECTORS[method]))
                else:
                    row[method]["windows"] = [{**asdict(w), "peaks": w.peaks.tolist()} for w in result.windows]
                label = harm_label(bpm, trial.reference)
                if label is not None:
                    harmonics.append([group, trial.name, method, number(trial.reference, 2), number(bpm, 2), label])
            records.append(row)
        if max_group is not None:
            lines.extend(max_report(trials, results[group], max_group))
    lines.extend(["", "ĐẦU RA XẤP XỈ NỬA HOẶC GẤP ĐÔI NHỊP THAM CHIẾU",
                  table(["Tập", "Lượt", "Phương án", "Tham chiếu", "PPG", "Loại"], harmonics) if harmonics else "Không ghi nhận đầu ra có cờ."])
    if ecg_records:
        lines.extend(["", "HIỆU CHỈNH VÀ ĐẾM NHỊP ECG THEO BẢN GHI", grade_beats(ecg_records, results)])
    lines.append("")
    (output / "polarity_report.txt").write_text("\n".join(lines), encoding="utf-8")
    (output / "polarity_details.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n", encoding="utf-8")


def max_report(trials, results, diagnostics):
    links, (timings, channels, correlations) = diagnostics
    rows, transport_rows = [], []
    prominence = Counter()
    for trial, link in zip(trials, links, strict=True):
        regular = [evaluate_window(trial.ir, detector).regular_interval_fraction for detector in DETECTORS.values()]
        rows.append([trial.name, number(trial.reference, 0), *[number(results[m][trial.name].bpm, 2) for m in METHODS],
                     *[number(None if r is None else 100 * r) for r in regular]])
        for key, sign in (("dương", 1), ("âm", -1)):
            window = replace(trial.ir, trace=sign * trial.ir.trace) if isinstance(trial.ir, PreparedPPGWindow) else trial.ir
            prominence[key] += evaluate_window(window, prominent_peaks).bpm is not None
        status = link["transport"]
        diag = status["ppg_diag"]
        transport_rows.append([trial.name, str(status["missing_raw_rows"]), str(status["nonincreasing_seq"]),
                               str(status["max_ppg_gap_ms"]), str(status["state_ppg_io_error_rows"]),
                               str(status["max_counters"]), str(diag["counter_change"]) if diag else "—",
                               str(diag["max_pending"]) if diag else "—"])
    summaries = []
    for name in ("Red", "IR"):
        channel_rows = [row for row in channels if row[1] == name]
        if not channel_rows:
            continue
        medians = []
        for column in (3, 5, 6, 8, 11):
            values = [float(row[column].replace(",", ".")) for row in channel_rows if row[column] != "—"]
            medians.append(number(np.median(values), 3) if values else "—")
        summaries.append([name, *medians, str(sum(int(row[4]) for row in channel_rows))])
    return [
        "", f"- Prominence để tái kiểm tra kết quả đánh giá độc lập, dương {prominence['dương']}/{len(trials)}, âm {prominence['âm']}/{len(trials)}.",
        table(["Lượt", "Đồng hồ", *METHODS, "Đều dương %", "Đều âm %"], rows),
        "", "CHẤT LƯỢNG RED–IR VÀ ĐƯỜNG TRUYỀN",
        table(["Lượt", "Mẫu", "Hz", "Gap ms", "Mốc trùng"], timings), "",
        table(["Lượt", "Kênh", "Min–max ADC", "DC", "Mẫu rail", "AC", "AC/DC %", "MAD", "Trôi DC %",
               "Bước lớn nhất @ s", "BPM ACF", "ACF r"], channels), "",
        "- Trung vị theo kênh trên các lượt có giá trị đo và tổng số mẫu chạm biên.",
        table(["Kênh", "DC", "AC", "AC/DC %", "Trôi DC %", "ACF r", "Tổng mẫu rail"], summaries), "",
        table(["Lượt", "Tương quan Red–IR"], correlations), "",
        "- Dòng mất tính từ sequence trong log gốc giữa dòng đầu và dòng cuối. Bộ đếm là cực đại ghi nhận từ lúc khởi động, theo thứ tự FIFO, trễ đọc, UART.",
        "- Cột Δ chẩn đoán theo thứ tự ALC_OVF, PWR_RDY, lỗi I²C PPG, lỗi I²C IMU.",
        table(["Lượt", "Dòng mất", "Seq bất thường", "Gap PPG lớn nhất ms", "STATE I/O", "Bộ đếm max",
               "Δ chẩn đoán", "FIFO pending max"], transport_rows),
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sensor_root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--matlab", default="matlab")
    parser.add_argument("--led-manifest", type=Path, help="Score the LED pilot by level instead of the archived cohorts")
    args = parser.parse_args()
    sensor = args.sensor_root
    max_paths = {"MAX30102 ABC": sensor / "ppg_abc_20261206" / "manifest.json",
                 "MAX30102 R": sensor / "ppg_periodicity_manifest_20261206.json"}
    groups, diagnostics = {}, {}
    if args.led_manifest:
        entries = json.loads(args.led_manifest.read_text(encoding="utf-8"))
        for level in ("D1", "D2", "D3", "D4"):
            subset = [e for e in entries if e["id"].split("-", 1)[0] == level]
            if subset:
                groups[level], links, measures = read_logs(args.led_manifest, subset)
                diagnostics[level] = (links, measures)
        if not groups:
            parser.error("The LED manifest contains no D1–D4 trials")
        ecg_records = []
    else:
        for group, manifest in max_paths.items():
            groups[group], links, measures = read_logs(manifest)
            diagnostics[group] = (links, measures)
        ecg_records = read_ecg_sets(sensor / "bidmc_ecg_20261206")
    for group, _, trials, _, _ in ecg_records:
        groups.setdefault(group, []).extend(trials)
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="msptd_", dir=args.output.resolve()) as work:
        reference = sensor / "ppg_ablation_20261206" / "reference"
        comparison = run_msptd([trial for trials in groups.values() for trial in trials], reference,
                               args.matlab, Path(work))
    print(f"MSPTDfast v2 evaluated on {len(comparison)} windows", flush=True)
    results = {group: {method: {t.name: evaluate_trial(t, method, comparison) for t in trials}
                       for method in METHODS} for group, trials in groups.items() if trials}
    groups = {group: trials for group, trials in groups.items() if trials}
    write_benchmark(args.output, groups, diagnostics, ecg_records, results)


if __name__ == "__main__":
    main()
