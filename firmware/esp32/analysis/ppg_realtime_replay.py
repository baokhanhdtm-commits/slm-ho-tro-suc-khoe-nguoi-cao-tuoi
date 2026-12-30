"""Replay raw MAX30102 in arrival order and compare filters on closed windows."""

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
from statistics import median

import numpy as np
from scipy.signal import sosfiltfilt

from ppg_peak_check import LOCKOUT_SECONDS, SAMPLE_HZ, match_peaks, plt
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import (
    PreparedPPGWindow,
    evaluate_window,
    negative_two_threshold_peaks,
    two_threshold_peaks,
)
from ppg_realtime import CausalBandpass, RealtimePPG, raw_sample

METHODS = {"V0": two_threshold_peaks, "V0-Negative": negative_two_threshold_peaks}
ARCHIVED_METHODS = (*METHODS, "MSPTDfast v2")


@dataclass(frozen=True)
class Capture:
    name: str
    cohort: str
    file: Path
    markers: Path
    archive_status: str


def metadata(path):
    with path.open(encoding="utf-8", errors="replace") as stream:
        return dict(line[2:].strip().split("=", 1) for line in stream if line.startswith("# ") and "=" in line)


def catalogue(root):
    trials = []
    specs = (("R", root / "ppg_periodicity_manifest_20261206.json"),
             ("ABC", root / "ppg_abc_20261206/manifest.json"), ("LED", root / "ppg_led/manifest.json"))
    views = set()
    for cohort, manifest in specs:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        for entry in entries:
            view = manifest.parent / entry["log"]
            original = metadata(view).get("source_log", view.name)
            trials.append(Capture(entry["id"], cohort, view.with_name(original), view, "completed"))
            views.add(view)
    for cohort, manifest in specs[1:]:
        for path in sorted(manifest.parent.glob("*.log")):
            if path in views:
                continue
            notes = metadata(path)
            status = notes.get("capture_status")
            if status:
                label = "failed" if status == "incomplete" else "additional_attempt"
                trials.append(Capture(path.stem, cohort, path, path, label))
    preflight = root / "ppg_led/followup/board_preflight"
    for path in sorted(preflight.glob("max30102_preflight_*.log")):
        # Interrupted board diagnostics are recorded separately from the 41 trials.
        trials.append(Capture(path.stem, "preflight", path, path, "board_diagnostic"))
    return trials


def compare_window(window, grid_ir, primary):
    trial = {"shared_acquisition_pass": isinstance(window, PreparedPPGWindow), "methods": {}}
    if not trial["shared_acquisition_pass"]:
        trial["reason"] = window.reasons[0]
        return trial
    reference = replace(window, trace=sosfiltfilt(CausalBandpass().sos, grid_ir))
    lockout = round(LOCKOUT_SECONDS * SAMPLE_HZ)
    for label, detector in METHODS.items():
        causal = primary if label == "V0-Negative" else evaluate_window(window, detector)
        zero = evaluate_window(reference, detector)
        peak_causal = detector(window.trace, window.valid, lockout)
        peak_zero = detector(reference.trace, reference.valid, lockout)
        pairs = match_peaks(peak_zero, peak_causal)
        shift = 1000 * np.median(pairs[:, 1] - pairs[:, 0]) / SAMPLE_HZ if len(pairs) else None
        trial["methods"][label] = {
            "causal_bpm": causal.bpm, "zero_phase_bpm": zero.bpm, "causal": asdict(causal), "zero_phase": asdict(zero),
            "peaks_causal": len(peak_causal), "peaks_zero_phase": len(peak_zero), "matched_peaks": len(pairs),
            "median_shift_ms": float(shift) if shift is not None else None,
        }
    return trial


def recovery_cases(events):
    incidents = []
    had_estimate = False
    incident = None
    for event in events:
        state, reason, now = event["state"], event["reason"], event["time_ms"]
        if state == "BPM_AVAILABLE":
            if incident is not None:
                incident["recovered_at_ms"] = now
                incident = None
            had_estimate = True
        elif state == "SIGNAL_INVALID" and reason != "stream_ended" and had_estimate and incident is None:
            incident = {"reason": reason, "lost_at_ms": now, "recovered_at_ms": None}
            incidents.append(incident)
        elif state in {"NO_CONTACT", "CONTACT_LOST"} or reason == "stream_ended":
            had_estimate = False
            incident = None
    return incidents


def summarize_capture(capture, events, engine, start, end, archive):
    marks = metadata(capture.markers)  # evaluation only, after the online replay
    first_mark = marks.get("contact_start_ms", marks.get("contact_detected_ms"))
    last_mark = marks.get("finger_release_ms", marks.get("capture_end_ms"))
    has_contact_markers = first_mark is not None and last_mark is not None
    left = max(start, int(first_mark)) if has_contact_markers else start
    right = min(end, int(last_mark)) if has_contact_markers else end
    values, exposure = [], 0
    for event, following in zip(events, events[1:]):
        if event["bpm"] is None:
            continue
        low = max(left, event["time_ms"])
        high = min(right, following["time_ms"], event["valid_until_ms"])
        if high > low:
            values.append((event["time_ms"], event["bpm"]))
            exposure += high - low
    bpms = [value for _, value in values]
    return {
        "trial": capture.name, "cohort": capture.cohort, "source": capture.file.name,
        "archive_status": capture.archive_status, "capture_error": marks.get("capture_error"),
        "coverage_basis": "recorded_contact" if has_contact_markers else "observed_stream",
        "scope_start_ms": left, "scope_end_ms": right, "duration_ms": max(0, right - left),
        "valid_ms": exposure, "first_bpm_ms": values[0][0] if values else None,
        "first_bpm_latency_s": (values[0][0] - left) / 1000 if values else None,
        "realtime_median_bpm": median(bpms) if bpms else None,
        "realtime_updates": len(bpms), "max_update_step_bpm": float(np.max(np.abs(np.diff(bpms)))) if len(bpms) > 1 else None,
        "median_update_step_bpm": float(np.median(np.abs(np.diff(bpms)))) if len(bpms) > 1 else None,
        "duplicate_samples_skipped": engine.duplicates, "detected_contact_ms": engine.first_contact_ms,
        "validated_off_baseline_ms": engine.first_baseline_ms,
        "offline_original": {method: archive[method]["bpm"] for method in ARCHIVED_METHODS} if archive else None,
        "recoveries": recovery_cases(events),
    }


def replay_capture(capture, archive, *, window_lengths=(30,), observe_policy=None, compare_filters=True):
    events, windows = [], []

    def observe(now, window, grid_ir, primary):
        check = compare_window(window, grid_ir, primary)
        bounds = window.acquisition if isinstance(window, PreparedPPGWindow) else window
        windows.append({
            "trial": capture.name, "observed_at_ms": now, "end_ms": bounds.window_end_ms, **check,
        })
        if bounds.window_end_ms is not None and bounds.window_end_ms > now + 1:
            raise AssertionError("Replay evaluated an unclosed window")

    engine = RealtimePPG(events.append, observe_window=observe if compare_filters else None,
                         window_lengths=window_lengths, observe_policy=observe_policy)
    now, start = 0, None
    with capture.file.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            line = line.rstrip()
            sample = raw_sample(line)
            if sample:
                arrival, tick, red, ir = sample
                now = max(now, arrival, tick)
                if start is None:
                    start = now
                engine.feed(now, tick, red, ir)
            elif line.startswith(("STATE,", "PPG_DIAG,", "RAW,")):
                fields = line.split(",")
                try:
                    now = max(now, int(fields[2 if fields[0] == "RAW" else 1]))
                except (IndexError, ValueError):
                    continue
                engine.advance(now)
                if fields[0] == "STATE" and fields[2] != "1":
                    engine.fault(now, "sensor_io_error")
    engine.finish(now)
    return summarize_capture(capture, events, engine, start if start is not None else now, now, archive), events, windows


def ratio(row):
    return 100 * row["valid_ms"] / row["duration_ms"] if row["duration_ms"] else 0.0


def count_metrics(rows, windows):
    main = [r for r in rows if r["archive_status"] == "completed"]
    summaries = []
    for label, subset in [("Tất cả", main), *[(group, [r for r in main if r["cohort"] == group]) for group in ("R", "ABC", "LED")]]:
        latencies = [r["first_bpm_latency_s"] for r in subset if r["first_bpm_latency_s"] is not None]
        time_share = 100 * sum(r["valid_ms"] for r in subset) / sum(r["duration_ms"] for r in subset)
        step = [r["median_update_step_bpm"] for r in subset if r["median_update_step_bpm"] is not None]
        summaries.append([label, f"{len(latencies)}/{len(subset)}", number(time_share, 1),
                          number(median(latencies) if latencies else None, 2),
                          number(median(step) if step else None, 2)])
    filters = []
    completed = {r["trial"] for r in main}
    paired = [row for row in windows if row["trial"] in completed and row["shared_acquisition_pass"]]
    for method in METHODS:
        measured = [row["methods"][method] for row in paired]
        differences = [abs(row["causal_bpm"] - row["zero_phase_bpm"]) for row in measured
                       if row["causal_bpm"] is not None and row["zero_phase_bpm"] is not None]
        shifts = [row["median_shift_ms"] for row in measured if row["median_shift_ms"] is not None]
        filters.append([
            method, str(len(measured)), str(sum(row["causal_bpm"] is not None for row in measured)),
            str(sum(row["zero_phase_bpm"] is not None for row in measured)), str(len(differences)),
            number(float(np.mean(differences)) if differences else None, 2),
            str(sum(row["matched_peaks"] for row in measured)),
            str(sum(row["peaks_causal"] for row in measured)),
            str(sum(row["peaks_zero_phase"] for row in measured)),
            number(median(shifts) if shifts else None, 1),
        ])
    comparison = []
    for method in ARCHIVED_METHODS:
        same = [r for r in main if r["offline_original"][method] is not None and r["realtime_median_bpm"] is not None]
        difference = [abs(r["offline_original"][method] - r["realtime_median_bpm"]) for r in same]
        comparison.append([method, str(sum(r["offline_original"][method] is not None for r in main)), str(len(same)),
                           number(float(np.mean(difference)) if difference else None, 2)])
    return main, summaries, filters, comparison


def write_report(path, rows, windows):
    main, summaries, filters, comparison = count_metrics(rows, windows)
    failed = [r for r in rows if r["archive_status"] == "failed"]
    episodes = [case for row in main for case in row["recoveries"]]
    recovered = [(item["recovered_at_ms"] - item["lost_at_ms"]) / 1000 for item in episodes
                 if item["recovered_at_ms"] is not None]
    missing_baseline = sum(r["validated_off_baseline_ms"] is None for r in main)
    late_baseline = sum(r["validated_off_baseline_ms"] is not None and
                        r["validated_off_baseline_ms"] > r["scope_start_ms"] for r in main)
    d3 = [r for r in main if r["trial"].startswith("D3-")]
    d3_coverage = 100 * sum(r["valid_ms"] for r in d3) / sum(r["duration_ms"] for r in d3)
    failed_with_bpm = [r["trial"] for r in failed if r["realtime_updates"]]
    rows_display = []
    for r in rows:
        offline = r["offline_original"] or {}
        rows_display.append([r["trial"], r["archive_status"], number(r["duration_ms"] / 1000, 1),
                             number(r["first_bpm_latency_s"], 2), number(ratio(r), 1),
                             number(r["realtime_median_bpm"], 2), str(r["realtime_updates"]),
                             *[number(offline.get(method), 2) for method in ARCHIVED_METHODS]])
    lines = [
        "REPLAY NGUYÊN MẪU BPM THỜI GIAN THỰC",
        f"- {len(main)} lượt hoàn tất và {len(failed)} lần thu đánh dấu thất bại. "
        f"Có {sum(r['archive_status'] == 'additional_attempt' for r in rows)} lượt ngoài manifest "
        f"và {sum(r['archive_status'] == 'board_diagnostic' for r in rows)} log kiểm tra board được báo riêng.",
        "- Các log được phát theo thứ tự xuất hiện và đồng hồ mô phỏng record_ms. Mẫu nội suy chỉ xuất hiện sau khi nhận đủ hai đầu. "
        "Mốc đặt/nhấc được đọc sau replay để tính chỉ số.",
        "- D3 (0x30), SPO2_CONFIG 0x27, 100 Hz, dải 4096 nA và FIFO averaging 1 là cấu hình đề xuất trên board. "
        "Replay dùng nguyên các mức LED lịch sử. BPM thời gian thực dùng V0-Negative, cửa sổ 30 giây và lịch cập nhật 5 giây.",
        "- Giá trị có hiệu lực đến lần cập nhật tiếp theo hoặc đến khi phát hiện lỗi, nhấc ngón hay thay đổi mức quang học. "
        "Kiểm tra mất stream tối đa 500 ms, kiểm tra timestamp trên 50 ms khi có mẫu kế tiếp.",
        f"- {missing_baseline}/{len(main)} lượt không có nền hợp lệ trước khi kết thúc stream. "
        f"{late_baseline}/{len(main)} lượt chỉ xác nhận được nền sau mốc tiếp xúc đã lưu. "
        "Một số log cũ bắt đầu khi đã đặt ngón, nên không suy đoán nền từ mẫu tương lai.",
        "- Tỷ lệ thời gian có BPM lấy số mili giây BPM còn hạn trong đoạn tiếp xúc đã ghi chia tổng thời gian tiếp xúc. "
        "Độ trễ tính từ mốc tiếp xúc đến lần xuất BPM hợp lệ đầu tiên. Bước BPM lấy chênh lệch tuyệt đối giữa hai lần xuất liên tiếp trong một lượt.",
        "- Cửa sổ Butterworth nhân quả và hai chiều dùng cùng khung 30 giây đã đóng, cùng dữ liệu và cùng kiểm tra chất lượng. "
        "Khớp đỉnh dùng dung sai 150 ms. Dịch dương nghĩa là bộ lọc nhân quả đánh dấu muộn hơn. Các cửa sổ chồng lấn.",
        "",
        table(["Nhóm", "Lượt có BPM", "Phủ %", "Trung vị đợi (s)", "Trung vị bước BPM"], summaries), "",
        f"- Trong bốn lượt D3, có {sum(r['realtime_updates'] > 0 for r in d3)}/{len(d3)} lượt xuất BPM. "
        f"Độ phủ toàn đoạn {number(d3_coverage, 1)}%. Riêng với lượt 55 giây, cửa sổ 30 giây giới hạn độ phủ tối đa khoảng 45% dù tín hiệu tốt.",
        "",
        table(["Bộ chọn", "Cửa sổ có tín hiệu", "Nhân quả đạt", "Hai chiều đạt", "Cùng đạt", "|Δ BPM| TB",
               "Đỉnh khớp", "Đỉnh nhân quả", "Đỉnh hai chiều", "Dịch trung vị ms"], filters), "",
        "- So sánh đầu ra đã lưu theo lượt. Vì cửa sổ gốc và chuỗi thời gian thực khác thời điểm, các chênh lệch mô tả này không phải sai số nhịp tim.",
        table(["Đối chứng ngoại tuyến", "Lượt có BPM", "Cùng có kết quả", "|Δ BPM| TB"], comparison), "",
        f"- Mất BPM sau khi đã xuất trong cùng lần tiếp xúc {len(episodes)} trường hợp. "
        f"Phục hồi trước khi tiếp xúc kết thúc {len(recovered)} trường hợp. "
        f"Trung vị thời gian phục hồi {number(median(recovered) if recovered else None, 2)} giây.",
        "- Nguyên nhân ghi nhận " + str(dict(Counter(item["reason"] for item in episodes))),
        "- Log thất bại và log chẩn đoán dùng để đánh giá phản ứng khi dữ liệu hỏng. Những log nguồn trùng bản cắt hoàn tất được ghi với trạng thái lưu trữ nhưng không phải hai lượt độc lập.",
        "- Lần thu có trạng thái thất bại nhưng có đoạn phát được BPM " + (", ".join(failed_with_bpm) or "0 lượt") +
        ". Trạng thái thu do phiên gốc ghi, còn BPM được tính trên đoạn tín hiệu hợp lệ đã xuất hiện.",
        "- Độ chính xác BPM cần ECG/thiết bị tham chiếu đồng bộ. Bảng này báo độ phủ, độ trễ, độ ổn định và độ chênh với đối chứng.",
        "",
        table(["Lượt", "Loại lưu", "Thời gian (s)", "Đợi (s)", "Phủ %", "RT BPM", "Số lần xuất",
               "V0 ngoại tuyến", "V0-Negative ngoại tuyến", "MSPTDfast v2 ngoại tuyến"], rows_display),
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def plot(path, rows):
    main = [r for r in rows if r["archive_status"] == "completed"]
    x = np.arange(len(main))
    plt.rcParams.update({"font.family": ["Times New Roman", "DejaVu Serif"]})
    fig, (ax, lower) = plt.subplots(2, 1, figsize=(15.2, 6.5), sharex=True, layout="constrained")
    fig.suptitle("Độ phủ và thời gian đến BPM đầu tiên trong 41 lượt MAX30102", fontsize=16, fontweight="bold")
    ax.bar(x, [ratio(r) for r in main], color="black", alpha=0.78)
    ax.set_ylabel("Thời gian có BPM (%)")
    lower.scatter([i for i, r in enumerate(main) if r["first_bpm_latency_s"] is not None],
                  [r["first_bpm_latency_s"] for r in main if r["first_bpm_latency_s"] is not None], color="black", s=20)
    lower.set_ylabel("Thời gian đến BPM (s)")
    lower.set_xticks(x, [r["trial"] for r in main], rotation=70)
    lower.set_xlabel("Lượt đo. Trống ở đồ thị dưới nghĩa là chưa xuất BPM trong đoạn tiếp xúc.")
    for panel in (ax, lower):
        panel.grid(axis="y", alpha=0.2)
        for boundary in (9.5, 24.5):
            panel.axvline(boundary, color="black", alpha=0.28, linestyle="--", linewidth=0.8)
    fig.savefig(path, dpi=145)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sensor_root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    root = args.sensor_root
    archive = {}
    for path in (root / "ppg_polarity_20261206/polarity_details.jsonl", root / "ppg_led/analysis/polarity_details.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["group"].startswith(("MAX30102", "D")):
                archive[row["trial"]] = row
    args.output.mkdir(parents=True, exist_ok=True)
    rows, windows = [], []
    with (args.output / "realtime_events.jsonl").open("w", encoding="utf-8") as stream:
        for capture in catalogue(root):
            row, events, comparisons = replay_capture(capture, archive.get(capture.name))
            rows.append(row)
            windows.extend(comparisons)
            for event in events:
                stream.write(json.dumps({"trial": capture.name, **event}, allow_nan=False) + "\n")
    for name, records in (("realtime_trials.jsonl", rows), ("filter_windows.jsonl", windows)):
        (args.output / name).write_text("\n".join(json.dumps(row, allow_nan=False) for row in records) + "\n", encoding="utf-8")
    write_report(args.output / "realtime_report.txt", rows, windows)
    plot(args.output / "realtime_coverage.png", rows)
    print(f"Replayed {len(rows)} logs and {len(windows)} causal windows.")


if __name__ == "__main__":
    main()
