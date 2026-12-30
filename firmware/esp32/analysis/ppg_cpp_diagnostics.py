"""Audit early optical rejection and the one alternative lockout, without changing gates."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path

import numpy as np

from ppg_cpp_parity import input_rows
from ppg_peak_check import EDGE_SECONDS, LOCKOUT_SECONDS, SAMPLE_HZ
from ppg_periodicity_benchmark import number, table
from ppg_polarity_benchmark import harm_label
from ppg_quality_check import (
    CONTACT_LEVEL_TOLERANCE,
    PreparedPPGWindow,
    QualityResult,
    evaluate_window,
    negative_two_threshold_peaks,
    two_threshold_peaks,
)
from ppg_realtime import CONTACT_GUARD_MS, UPDATE_MS, RealtimePPG, min_intervals_for
from ppg_realtime_replay import catalogue
from ppg_window_ecg import causal_pleth, ecg_records, ecg_reference, errors
from ppg_window_study import aggregate, load_rows, stats_line, write_jsonl


def deviations_by_run(time_ms, deviations):
    indices = np.flatnonzero(deviations)
    if not len(indices):
        return []
    groups = np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1)
    return [
        {
            "start_s": float(time_ms[chunk[0]] / 1000),
            "end_s": float(time_ms[chunk[-1]] / 1000),
            "samples": len(chunk),
            "max_delta_pct": float(100 * np.max(np.abs(deviations[chunk]))),
        }
        for chunk in groups
    ]


def inspect_first_10s(capture, decision):
    timeline = list(input_rows(capture.file))
    now, end = decision["observed_ms"], decision["end_ms"]
    start = end - 10000
    trace = {}
    engine = RealtimePPG(lambda _: None, window_lengths=(10,),
                         observe_filter=lambda tick, value: trace.update({tick: value}))
    for kind, tick, *sample in timeline:
        if tick > now:
            break
        if kind == "S":
            engine.feed(tick, *sample)
        elif kind != "X":
            engine.advance(tick)
            if kind == "F":
                engine.fault(tick, "sensor_io_error")
    raw = np.array([point for point in engine.native if start <= point[0] < end])
    ticks = np.arange(start, end, 10)
    values = np.array([trace[t] for t in ticks])
    time = ticks / 1000
    valid = (time >= time[0] + EDGE_SECONDS) & (time < time[-1] - EDGE_SECONDS)
    diagnostic = evaluate_window(PreparedPPGWindow(time, values, valid, QualityResult()),
                                 negative_two_threshold_peaks, min_intervals=min_intervals_for(10))
    dc = np.median(raw[:, 1:], axis=0)
    delta = (raw[:, 1:] - dc) / dc
    violations = np.abs(raw[:, 1:] - dc) > CONTACT_LEVEL_TOLERANCE * dc
    marker = {"earliest_s": float((raw[violations.any(axis=1), 0].min() - start) / 1000),
              "latest_s": float((raw[violations.any(axis=1), 0].max() - start) / 1000)}
    results = {}
    for i, channel in enumerate(("Red", "IR")):
        results[channel] = {
            "median_adc": float(dc[i]), "min_adc": int(raw[:, i + 1].min()), "max_adc": int(raw[:, i + 1].max()),
            "above": int(np.count_nonzero(violations[:, i] & (delta[:, i] > 0))),
            "below": int(np.count_nonzero(violations[:, i] & (delta[:, i] < 0))),
            "runs": deviations_by_run(raw[:, 0] - start, np.where(violations[:, i], delta[:, i], 0)),
        }
    peaks = negative_two_threshold_peaks(values, valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
    return {
        "trial": capture.name, "log": capture.file.name, "window_ms": [start, end],
        "samples": len(raw), "failed_raw_gate": decision["candidates"]["10"]["reasons"], "accepted_bpm": None,
        "marker": marker, "any_bad_samples": int(np.count_nonzero(violations.any(axis=1))),
        "red_ir": results, "diagnostic_peak_s": ((ticks[peaks] - start) / 1000).tolist(),
        "diagnostic_bpm": diagnostic.bpm, "diagnostic": asdict(diagnostic),
    }


def early_audit(root, prior):
    captures = {capture.name: capture for capture in catalogue(root) if capture.archive_status == "completed"}
    previous = load_rows(prior / "max_trials.jsonl")
    scopes = {row["trial"]: row for row in previous if row["policy"] == "30s" and row["archive_status"] == "completed"}
    first = {}
    for row in load_rows(prior / "max_windows.jsonl"):
        trial = row["trial"]
        if row["policy"] == "10s" and trial in scopes:
            scope = scopes[trial]
            if scope["scope_start_ms"] <= row["observed_ms"] < scope["scope_end_ms"]:
                first.setdefault(trial, row)
    assert len(first) == 31
    findings = []
    for trial, item in first.items():
        assert item["candidates"]["10"]["reasons"] == ["unstable_raw_contact_in_window"]
        findings.append(inspect_first_10s(captures[trial], item))
    return findings, previous


def write_optical_report(path, cases, rows):
    by_type = Counter()
    for row in cases:
        channels = [key for key, col in row["red_ir"].items() if col["above"] + col["below"]]
        by_type["+".join(channels)] += 1
    found = [
        "KIỂM TRA 31 CỬA SỔ 10 GIÂY ĐẦU TIÊN",
        "- Cổng bị vi phạm ở mọi cửa sổ là ổn định tiếp xúc. Trên các mẫu RAW thực, ít nhất một trong hai kênh lệch quá ±5% so với trung vị của chính kênh trong cửa sổ. Biên được kiểm tra trên số đếm ADC trước lọc.",
        "- Toạ độ theo giây từ đầu cửa sổ. Bảng JSON lưu mọi đoạn vượt ngưỡng liên tiếp theo kênh, số mẫu, biên độ cực đại và số mẫu vượt trên/dưới. Đầu mút của đoạn là thời điểm mẫu vi phạm đầu/cuối.",
        "- Phát hiện đáy âm trên IR đã lọc nhân quả, vẫn giữ khoảng khóa 0,50 s, độ đều 80%, tối thiểu bốn khoảng và giới hạn FFT. Cột qua kiểm tra nhịp là chẩn đoán. BPM hợp lệ vẫn trống do cổng tiếp xúc.",
        "",
        "- Kênh vi phạm " + ", ".join(f"{label} {count}/31" for label, count in sorted(by_type.items())) + ".",
        f"- Nếu chỉ xét bộ chọn nhịp, {sum(x['diagnostic_bpm'] is not None for x in cases)}/31 cửa sổ qua các kiểm tra nhịp. Đây là ứng viên cần rà soát, không ghi đè quyết định tiếp xúc.",
        "",
    ]
    formatted = []
    for row in cases:
        marker = row["marker"]
        formatted.append([
            row["trial"], f"{marker['earliest_s']:.2f}–{marker['latest_s']:.2f}",
            str(row["any_bad_samples"]),
            *[f"{row['red_ir'][channel]['above']}/{row['red_ir'][channel]['below']}" for channel in ("Red", "IR")],
            str(len(row["diagnostic_peak_s"])), number(row["diagnostic"]["interval_candidate_bpm"], 2),
            number(row["diagnostic"]["spectral_candidate_bpm"], 2),
            "đạt" if row["diagnostic_bpm"] is not None else ", ".join(row["diagnostic"]["reasons"]),
        ])
    found.extend([
        table(["Lượt", "Vi phạm đầu–cuối s", "Mẫu vi phạm", "Red trên/dưới", "IR trên/dưới",
               "Số đáy", "Ứng viên khoảng", "Ứng viên phổ", "Nhịp"], formatted), "",
        "ĐỘ PHỦ THEO ĐIỀU KIỆN CÓ NỀN",
        "- Tập đủ nền được định nghĩa trước là nền hợp lệ đã xuất hiện chậm nhất tại mốc bắt đầu đoạn tiếp xúc ghi trong log. Các lượt chỉ thấy nền sau mốc này vẫn được giữ trong kết quả 41 lượt.",
    ])
    performance = []
    for policy in ("30s", "adaptive"):
        complete = [row for row in rows if row["archive_status"] == "completed" and row["policy"] == policy]
        ready = [row for row in complete if row["validated_off_baseline_ms"] is not None and
                 row["validated_off_baseline_ms"] <= row["scope_start_ms"]]
        for label, group in (("41 lượt", complete), ("Đủ nền", ready)):
            performance.append(stats_line(f"{policy} | {label}", aggregate(group)))
    found.append(table(["Phương án", "Lượt có BPM", "Phủ toàn %", "Đủ mẫu", "Phủ sau đủ mẫu %",
                        "Đợi trung vị (s)", "BPM ≤15 s"], performance))
    path.write_text("\n".join(found) + "\n", encoding="utf-8")


def negative_030(values, valid, _baseline_lockout):
    return two_threshold_peaks(-values, valid, round(0.30 * SAMPLE_HZ))


def band(bpm):
    if bpm < 60:
        return "<60"
    if bpm < 90:
        return "60–<90"
    return "90–120" if bpm <= 120 else ">120"


def spacing_study(root):
    for dataset, split, subject, name, rate, pleth, peaks in ecg_records(root):
        regular_grid, trace = causal_pleth(pleth, rate)
        guard = CONTACT_GUARD_MS * SAMPLE_HZ // 1000
        for end in range(30 * SAMPLE_HZ, len(trace) - guard + 1, UPDATE_MS * SAMPLE_HZ // 1000):
            ref = ecg_reference(peaks, end / SAMPLE_HZ - 29, end / SAMPLE_HZ - 1)
            if ref is None:
                continue
            raw = regular_grid[end - 30 * SAMPLE_HZ:end]
            filtered = trace[end - 30 * SAMPLE_HZ:end]
            if not np.all(np.isfinite(filtered)) or np.ptp(raw) == 0 or not np.all(np.isfinite(regular_grid[end:end + guard])):
                continue
            time = np.arange(len(filtered)) / SAMPLE_HZ
            valid = (time >= EDGE_SECONDS) & (time < time[-1] - EDGE_SECONDS)
            ir = PreparedPPGWindow(time, filtered, valid, QualityResult())
            comparisons = {}
            for label, detector in (("0.50", negative_two_threshold_peaks), ("0.30", negative_030)):
                q = evaluate_window(ir, detector)
                selected = detector(ir.trace, ir.valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
                intervals = np.diff(ir.time[selected])
                comparisons[label] = {
                    "bpm": q.bpm, "candidate_bpm": q.interval_candidate_bpm, "reasons": q.reasons,
                    "peaks": len(selected), "separations_300_490ms": int(np.count_nonzero((intervals >= .299999) & (intervals < .499999))),
                    "possible_secondary": int(np.count_nonzero(intervals < 0.60 * 60 / ref)),
                }
            yield {"dataset": dataset, "split": split, "subject": subject, "record": name, "end_ms": 10 * end,
                   "reference": ref, "band": band(ref), "lockout": comparisons}


def lockout_report(path, cases):
    lines = [
        "ĐỐI CHỨNG KHOẢNG KHÓA 0,30 VÀ 0,50 GIÂY",
        "- Dùng cùng mốc 30 giây, cùng IR lọc nhân quả và cùng ECG trong phần hữu hiệu sau khi bỏ biên. Giữ nguyên cổng độ đều, FFT và số khoảng tối thiểu. Chỉ thay khoảng khóa trong đường đối chứng riêng.",
        "- MAE/RMSE báo trên BPM đã xuất. Nửa và gấp đôi dùng tỷ số 0,45–0,55 và 1,8–2,2 so với ECG. Cột nửa UV đếm cả ứng viên trước cổng chất lượng.",
        "- Cột nghi đỉnh phụ đếm khoảng PPG ngắn hơn 60% chu kỳ ECG trong cả cửa sổ đạt và bị loại. Đây là chỉ báo theo khoảng, có thể bao gồm biến thiên nhịp thật. Các khoảng 300–490 ms được đếm riêng vì có thể hợp lệ ở nhịp nhanh.",
        "",
    ]
    groups = defaultdict(list)
    for row in cases:
        groups[row["dataset"], row["split"]].append(row)
    for (dataset, split), group in sorted(groups.items()):
        lines.append(f"{dataset.upper()} {split.upper()}")
        metrics, paired = [], []
        for interval in ("<60", "60–<90", "90–120", ">120"):
            selected = [row for row in group if row["band"] == interval]
            both = [row for row in selected if all(v["bpm"] is not None for v in row["lockout"].values())]
            for label in ("0.50", "0.30"):
                samples = errors([(row["lockout"][label]["bpm"], row["reference"]) for row in selected
                                  if row["lockout"][label]["bpm"] is not None])
                candidates_half = sum(harm_label(row["lockout"][label]["candidate_bpm"], row["reference"]) == "half"
                                      for row in selected)
                metrics.append([interval, label, f"{samples['n']}/{len(selected)}", str(len({row['subject'] for row in selected})),
                                number(samples["mae"], 2), number(samples["rmse"], 2), str(samples["half"]),
                                str(samples["double"]), str(candidates_half),
                                str(sum(row["lockout"][label]["possible_secondary"] for row in selected)),
                                str(sum(row["lockout"][label]["separations_300_490ms"] for row in selected))])
            a, b = [errors([(row["lockout"][label]["bpm"], row["reference"]) for row in both]) for label in ("0.50", "0.30")]
            paired.append([interval, str(len(both)), f"{number(a['mae'],2)} → {number(b['mae'],2)}",
                           f"{number(a['rmse'],2)} → {number(b['rmse'],2)}"])
        lines.extend([
            table(["Dải ECG", "Khóa s", "Có BPM", "Người", "MAE", "RMSE", "½", "2×",
                   "Nửa UV", "Nghi đỉnh phụ", "Khoảng 300–490 ms"], metrics), "",
            table(["Dải ECG chung", "N", "MAE 0,50 → 0,30", "RMSE 0,50 → 0,30"], paired), "",
        ])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sensor_root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    findings, previous = early_audit(args.sensor_root, args.sensor_root / "ppg_realtime/window_study")
    write_jsonl(args.output / "early_rejections.jsonl", findings)
    write_optical_report(args.output / "early_rejections.txt", findings, previous)
    print("Completed 31 early-window audits", flush=True)
    cases = list(spacing_study(args.sensor_root / "bidmc_ecg_20261206"))
    write_jsonl(args.output / "lockout_windows.jsonl", cases)
    lockout_report(args.output / "lockout_report.txt", cases)
    print(f"Lockout compared on {len(cases)} matched PPG–ECG windows")


if __name__ == "__main__":
    main()
