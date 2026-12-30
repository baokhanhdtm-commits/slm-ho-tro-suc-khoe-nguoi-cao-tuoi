"""One predeclared realtime window comparison on the archived MAX30102 streams."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path
from statistics import median

from ppg_periodicity_benchmark import number, table
from ppg_realtime import min_intervals_for
from ppg_realtime_replay import catalogue, replay_capture

POLICIES = {"10s": (10,), "15s": (15,), "20s": (20,), "30s": (30,), "adaptive": (30, 20, 15, 10)}
CAUSES = {
    "valid": "BPM hợp lệ",
    "baseline": "Thiếu nền",
    "window": "Chưa đủ cửa sổ",
    "contact": "Tiếp xúc chưa ổn định",
    "intervals": "Thiếu khoảng nhịp",
    "regularity": "Độ đều không đạt",
    "fft": "FFT không đồng thuận",
    "transport": "Mất luồng hoặc I/O",
    "expired": "BPM hết hạn",
    "other": "Khác",
}
CONTACT_REASONS = {"unstable_raw_contact_in_window", "current_contact_unstable",
                   "optical_level_changed", "optical_level_low", "release_confirmed"}
TRANSPORT_REASONS = {"stream_timeout", "ppg_timestamp_discontinuity", "sensor_io_error", "stream_ended"}


def is_ready(event):
    return (event["quality"] is not None and event["reason"] != "insufficient_ppg_samples")


def cause(event):
    state, reason = event["state"], event["reason"]
    if event["bpm"] is not None:
        return "valid"
    if reason == "estimate_expired":
        return "expired"
    if reason in TRANSPORT_REASONS:
        return "transport"
    if state == "AWAIT_BASELINE":
        return "baseline"
    if reason == "too_few_ir_peak_intervals":
        return "intervals"
    if reason == "ir_peak_intervals_irregular":
        return "regularity"
    if reason == "spectral_and_interval_bpm_disagree":
        return "fft"
    if reason in CONTACT_REASONS or state in {"NO_CONTACT", "CONTACT_LOST", "CONTACT_SETTLING"}:
        return "contact"
    if reason == "insufficient_ppg_samples" or state in {"CONTACT_DETECTED", "ACQUIRING", "EVALUATING"}:
        return "window"
    return "other"


def audit_timeline(row, events):
    left, right = row["scope_start_ms"], row["scope_end_ms"]
    duration = Counter()
    coexisting = Counter()
    expiry_gaps = []
    ready = None
    for event, following in zip(events, events[1:]):
        if is_ready(event) and event["time_ms"] < right and ready is None:
            ready = max(left, event["time_ms"])
        start, stop = max(left, event["time_ms"]), min(right, following["time_ms"])
        elapsed = max(0, stop - start)
        category = cause(event)
        if category == "valid":
            active = max(0, min(stop, event["valid_until_ms"]) - start)
            duration["valid"] += active
            duration["expired"] += elapsed - active
        else:
            duration[category] += elapsed
        if event["quality"] and event["bpm"] is None:
            if {"ir_peak_intervals_irregular", "spectral_and_interval_bpm_disagree"} <= set(event["quality"]["reasons"]):
                coexisting["regularity_and_fft_ms"] += elapsed
        if event["reason"] == "estimate_expired" and left <= event["time_ms"] < right:
            expiry_gaps.append(elapsed)
    # The saved replay has events from the first raw sample. Empty streams
    # and rare leading periods without events still have a defined attribution.
    unassigned = row["duration_ms"] - sum(duration.values())
    if unassigned < 0:
        raise ValueError(f"Overlapping intervals in {row['trial']}")
    duration["baseline"] += unassigned
    if duration["valid"] != row["valid_ms"]:
        raise ValueError(f"Coverage does not match original event integration in {row['trial']}")
    return {
        "cause_ms": dict(duration), "overlap_ms": dict(coexisting),
        "ready_ms": ready, "post_init_ms": right - ready if ready is not None else 0,
        "expiry_events": len(expiry_gaps), "expiry_zero": sum(gap == 0 for gap in expiry_gaps),
        "expiry_max_ms": max(expiry_gaps, default=0),
    }


def load_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def write_jsonl(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(row, allow_nan=False) + "\n")


def audited_previous(previous):
    grouped = defaultdict(list)
    for event in load_rows(previous / "realtime_events.jsonl"):
        grouped[event["trial"]].append(event)
    return {r["trial"]: (r, grouped[r["trial"]]) for r in load_rows(previous / "realtime_trials.jsonl")
            if r["archive_status"] in {"completed", "failed"}}


def percent(numerator, denominator):
    return number(100 * numerator / denominator, 2) if denominator else "—"


def aggregate(rows):
    active = [r for r in rows if r["realtime_updates"]]
    latencies = [r["first_bpm_latency_s"] for r in active]
    valid = sum(r["valid_ms"] for r in rows)
    dc = Counter()
    for row in rows:
        dc.update(row["cause_ms"])
    return {
        "eligible": len(rows), "bpm_trials": len(active),
        "whole_ms": sum(r["duration_ms"] for r in rows), "post_init_ms": sum(r["post_init_ms"] for r in rows),
        "reached_init": sum(r["ready_ms"] is not None for r in rows),
        "valid_ms": valid, "median_first_s": median(latencies) if latencies else None,
        "first_within_15s": sum(latency <= 15 for latency in latencies),
        "cause_ms": dict(dc),
        "expiry_events": sum(r["expiry_events"] for r in rows), "expiry_zero": sum(r["expiry_zero"] for r in rows),
        "expiry_max_ms": max((r["expiry_max_ms"] for r in rows), default=0),
        "overlap_ms": sum(r["overlap_ms"].get("regularity_and_fft_ms", 0) for r in rows),
    }


def stats_line(label, stats):
    n = stats["eligible"]
    return [label, f"{stats['bpm_trials']}/{n}", percent(stats["valid_ms"], stats["whole_ms"]),
            f"{stats['reached_init']}/{n}", percent(stats["valid_ms"], stats["post_init_ms"]),
            number(stats["median_first_s"], 2), f"{stats['first_within_15s']}/{n}"]


def write_report(path, summaries, rows):
    previous = summaries["30s"]
    lines = [
        "SO SÁNH CỬA SỔ BPM TRÊN LOG MAX30102",
        "- Giữ Butterworth nhân quả, V0-Negative, độ đều 80%, khoảng khóa 0,5 giây, FFT/interval lệch tối đa 5 BPM và lịch cập nhật 5 giây.",
        "- Số khoảng tối thiểu theo ceil(12 × thời gian sau bỏ mép / 28), lần lượt 4, 6, 8, 12. Thích nghi thử 30, 20, 15, 10 giây và lấy cửa sổ dài nhất đã đủ mẫu và đạt kiểm tra. Khi cả bốn bị loại, lý do của cửa sổ ngắn nhất là lý do hiện hành, còn chi tiết từng cửa sổ vẫn lưu.",
        "- Độ phủ toàn đoạn dùng thời gian tiếp xúc được ghi trong log. Lần thu thiếu mốc dùng khoảng quan sát RAW, và ghi riêng. Sau khởi tạo tính từ cửa sổ đầu tiên đủ mẫu của phương án, kể cả cửa sổ bị loại về chất lượng. Báo số lượt đạt mốc này.",
        "- Trạng thái bpm=null được giữ tới sự kiện tiếp theo. Khi đồng thời lỗi độ đều và FFT, thời gian được tính vào độ đều vì là lý do đầu tiên. Thời lượng đồng thời được ghi riêng.",
        "",
        "PHÂN RÃ BẢN HIỆN TẠI 30 GIÂY",
    ]
    rows_causes = []
    for cause_name, label in CAUSES.items():
        valid, failed = previous["completed"], previous["failed"]
        a = valid["cause_ms"].get(cause_name, 0)
        b = failed["cause_ms"].get(cause_name, 0)
        rows_causes.append([label, number(a / 1000, 3), percent(a, valid["whole_ms"]),
                            number(b / 1000, 3), percent(b, failed["whole_ms"])])
    lines += [
        table(["Lý do", "Hoàn tất (s)", "%", "Thất bại (s)", "%"], rows_causes), "",
        f"- Cả độ đều lẫn FFT bị loại đồng thời trong {previous['completed']['overlap_ms'] / 1000:.3f} giây ở nhóm hoàn tất.",
    ]
    for label, subset in (("Hoàn tất", previous["completed"]), ("Thất bại", previous["failed"])):
        lines.append(
            f"- {label} có {subset['expiry_events']} sự kiện hết hạn, {subset['expiry_zero']} sự kiện trùng thời điểm "
            f"đánh giá lại. Khoảng trống hết hạn lớn nhất {subset['expiry_max_ms']} ms. "
            f"Tổng trống {subset['cause_ms'].get('expired', 0)} ms."
        )
    lines.append("")
    for cohort in ("completed", "D3", "failed"):
        title = {"completed": "41 LƯỢT HOÀN TẤT", "D3": "4 LƯỢT D3 TRONG NHÓM HOÀN TẤT",
                 "failed": "17 LẦN THU THẤT BẠI"}[cohort]
        lines.extend([title,
                      table(["Phương án", "Lượt có BPM", "Phủ toàn %", "Đủ mẫu", "Phủ sau đủ mẫu %",
                             "Đợi trung vị (s)", "BPM ≤15 s"],
                            [stats_line(name, aggregate_rows[cohort]) for name, aggregate_rows in summaries.items()]), ""])
    for policy in POLICIES:
        counts = Counter(row["coverage_basis"] for row in rows if row["policy"] == policy and row["archive_status"] == "failed")
        if policy == "30s":
            lines.append(f"- Nhóm thất bại có {counts['recorded_contact']} log có đủ mốc tiếp xúc và {counts['observed_stream']} log dùng khoảng quan sát.")
    lines.append("- Chỉ số đối chiếu ECG được trình bày riêng. Các lượt MAX30102 chủ yếu dùng để đo độ trễ, độ phủ và trạng thái thu.")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sensor_root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    prior = audited_previous(args.sensor_root / "ppg_realtime")
    captures = [c for c in catalogue(args.sensor_root) if c.archive_status in {"completed", "failed"}]
    assert Counter(c.archive_status for c in captures) == {"completed": 41, "failed": 17}
    rows = []
    with (args.output / "max_windows.jsonl").open("w", encoding="utf-8") as stream:
        for policy, lengths in POLICIES.items():
            for capture in captures:
                def observe(now, end, selected, results):
                    if end > now + 1:
                        raise AssertionError("Window crossed the causal horizon")
                    stream.write(json.dumps({
                        "trial": capture.name, "policy": policy, "observed_ms": now, "end_ms": end,
                        "selected_s": selected, "bpm": results[selected].bpm,
                        "candidates": {n: asdict(result) for n, result in results.items()},
                    }, allow_nan=False) + "\n")

                row, events, _ = replay_capture(capture, None, window_lengths=lengths,
                                               observe_policy=observe, compare_filters=False)
                if policy == "30s":
                    original_events = [{k: v for k, v in e.items() if k != "trial"} for e in prior[capture.name][1]]
                    if json.dumps(events, sort_keys=True) != json.dumps(original_events, sort_keys=True):
                        raise AssertionError(f"30 s changed a baseline event in {capture.name}")
                rows.append({"policy": policy, **row, **audit_timeline(row, events)})
            print(f"MAX30102 {policy}: 58 logs", flush=True)
    summaries = {}
    for policy in POLICIES:
        selected = [row for row in rows if row["policy"] == policy]
        summaries[policy] = {
            "completed": aggregate([row for row in selected if row["archive_status"] == "completed"]),
            "failed": aggregate([row for row in selected if row["archive_status"] == "failed"]),
            "D3": aggregate([row for row in selected if row["archive_status"] == "completed" and row["trial"].startswith("D3-")]),
            "minimum_intervals": {length: min_intervals_for(length) for length in POLICIES[policy]},
        }
    write_jsonl(args.output / "max_trials.jsonl", rows)
    (args.output / "max_summary.json").write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    write_report(args.output / "max_report.txt", summaries, rows)


if __name__ == "__main__":
    main()
