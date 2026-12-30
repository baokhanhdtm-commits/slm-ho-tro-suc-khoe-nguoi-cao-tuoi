"""Audit MAX30102 acquisition, peak polarity, and pre-gate MSPTD detections."""

import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from ppg_ablation import (
    MIN_INTERVALS, MSPTD_NAME, evaluate_trial, read_development, run_msptd, scheduled_windows,
)
from ppg_peak_check import SAMPLE_HZ, prominent_peaks, read_ppg_log
from ppg_periodicity import measure_segment
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import PreparedPPGWindow, evaluate_window, two_threshold_peaks


MAX_18_BIT_CODE = (1 << 18) - 1


def raw_timing(path, start, end):
    records = []
    ticks = []
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            fields = line.rstrip().split(",")
            if len(fields) == 17 and fields[0] == "RAW" and fields[4] == "1":
                try:
                    sample_ms = int(fields[5])
                    record_ms = int(fields[2])
                except ValueError:
                    continue
                if start <= sample_ms < end:
                    ticks.append(sample_ms)
                    records.append(record_ms)
    duration = records[-1] - records[0] if len(records) >= 2 else 0
    rate = 1000 * (len(records) - 1) / duration if duration > 0 else None
    gaps = np.diff(ticks)
    return len(records), rate, int(np.max(gaps, initial=0)), int(np.count_nonzero(gaps == 0))


def channel_row(name, channel, raw, adc_times, prepared):
    dc = float(np.median(raw))
    rail_count = np.count_nonzero((raw <= 0) | (raw >= MAX_18_BIT_CODE))
    last_drift = 100 * (np.median(raw[-500:]) - np.median(raw[:500])) / dc if dc > 0 else None
    jump = int(np.argmax(np.abs(np.diff(raw))))
    jump_text = f"{int(raw[jump + 1]) - int(raw[jump]):+d} @ {number(adc_times[jump + 1], 2)}"
    ac = mad = corr = cycle = None
    if isinstance(prepared, PreparedPPGWindow):
        filtered = prepared.trace[prepared.valid]
        ac = float(np.diff(np.percentile(filtered, [5, 95]))[0])
        mad = float(np.median(np.abs(filtered - np.median(filtered))))
        repeated = measure_segment(prepared.time[prepared.valid], filtered)
        corr = repeated.correlation
        cycle = 60 / repeated.period_s if repeated.period_s is not None else None
    ac_dc = 100 * ac / dc if ac is not None and dc > 0 else None
    return [name, channel, f"{raw.min()}–{raw.max()}", number(dc, 0), str(rail_count),
            number(ac, 2), number(ac_dc, 3), number(mad, 2), number(last_drift, 3),
            jump_text, number(cycle), number(corr, 2)]


def audit_channels(entries, trials, root):
    timing = []
    channels = []
    correlations = []
    for entry, trial in zip(entries, trials, strict=True):
        path = root / entry["log"]
        samples, meta = read_ppg_log(path)
        quality = trial.ir.acquisition if isinstance(trial.ir, PreparedPPGWindow) else trial.ir
        release = int(meta.get("finger_release_ms", samples[-1, 0] + 1))
        start = quality.window_start_ms or release - 30000
        end = quality.window_end_ms or release
        chosen = samples[(samples[:, 0] >= start) & (samples[:, 0] < end)]
        if len(chosen) < 2:
            continue
        count, rate, gap, duplicate_count = raw_timing(path, start, end)
        timing.append([trial.name, str(count), number(rate, 3), str(gap), str(duplicate_count)])
        for index, channel, trace in [(1, "Red", trial.red), (2, "IR", trial.ir)]:
            channels.append(channel_row(trial.name, channel, chosen[:, index],
                                        (chosen[:, 0] - start) / 1000, trace))
        similarity = None
        if isinstance(trial.ir, PreparedPPGWindow) and trial.red is not None:
            valid = trial.ir.valid
            similarity = np.corrcoef(trial.red.trace[valid], trial.ir.trace[valid])[0, 1]
        correlations.append([trial.name, number(similarity, 3)])
    return timing, channels, correlations


def describe_quality(result):
    value = number(result.interval_candidate_bpm, 2)
    regular = number(100 * result.regular_interval_fraction if result.regular_interval_fraction is not None else None)
    return f"{value} / {regular}% / {'giữ' if result.bpm is not None else 'loại'}"


def compare_polarity(trials):
    for trial in trials:
        positive = trial.ir
        negative = replace(positive, trace=-positive.trace) if isinstance(positive, PreparedPPGWindow) else positive
        yield [trial.name, number(trial.reference, 0), *[
            describe_quality(evaluate_window(w, detector))
            for detector in (two_threshold_peaks, prominent_peaks) for w in (positive, negative)
        ]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("ablation_dir", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--matlab", default="matlab")
    args = parser.parse_args()
    entries = json.loads(args.manifest.read_text(encoding="utf-8"))
    trials = list(read_development(args.manifest, args.ablation_dir / "peak_review_labels.json"))
    timing, channels, correlations = audit_channels(entries, trials, args.manifest.parent)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="msptd_", dir=args.output.parent.resolve()) as temporary:
        detections = run_msptd(trials, args.ablation_dir / "reference", args.matlab, Path(temporary))
    msptd_rows = []
    trial_rows = []
    counts = Counter()
    for trial in trials:
        baseline = evaluate_trial(trial, "V0", {})
        comparison = evaluate_trial(trial, MSPTD_NAME, detections)
        trial_rows.append([trial.name, number(trial.reference, 0), number(baseline.bpm, 2),
                           number(comparison.bpm, 2), number(comparison.covered_samples / SAMPLE_HZ)])
        for scored in comparison.windows:
            counts[scored.reason or "đạt"] += 1
            msptd_rows.append([trial.name, number(scored.start / SAMPLE_HZ, 2), str(len(scored.peaks)),
                               number(100 * scored.regular_fraction), number(scored.bpm, 2),
                               scored.reason or "đạt"])

    args.output.write_text("\n".join([
        "KIỂM TRA THU PPG MAX30102",
        "- Dùng cửa sổ tiếp xúc 30 s trước mốc nhấc ngón hoặc mốc kết thúc thu theo thời gian.",
        "- Tốc độ là số mẫu PPG thu được chia thời gian thực thi theo record_ms. Khoảng mẫu dùng ppg_ms nội suy từ FIFO.",
        "- Chạm rail tính với mã ADC 18 bit 0 và 262143. DC, trôi DC và xung đọc từ số đếm thô.",
        "- AC lấy phân vị 95 trừ phân vị 5 trên PPG lọc. AC/DC là tỷ số kỹ thuật. ACF chỉ gợi ý chu kỳ.",
        "", "TỐC ĐỘ VÀ DẤU THỜI GIAN",
        table(["Lượt", "Mẫu", "Hz quan sát", "Khoảng dài nhất (ms)", "Mốc trùng"], timing),
        "", "TÍN HIỆU RED VÀ IR",
        table(["Lượt", "Kênh", "Min–max ADC", "DC", "Mẫu chạm rail", "AC", "AC/DC %", "MAD",
               "Trôi DC %", "Bước lớn nhất @ s", "BPM ACF", "ACF r"], channels),
        "", "TƯƠNG QUAN RED–IR SAU LỌC (r tại độ trễ 0)", table(["Lượt", "r"], correlations),
        "", "ĐỈNH DƯƠNG VÀ ĐÁY ÂM",
        "- Mỗi ô ghi BPM ứng viên / tỷ lệ khoảng đều / kết quả kiểm tra. Cùng tiền xử lý và cùng điều kiện xét trong mỗi cặp.",
        table(["Lượt", "Đồng hồ", "Hai ngưỡng +", "Hai ngưỡng −", "Nổi bật +", "Nổi bật −"], list(compare_polarity(trials))),
        "", "BPM TỪNG LƯỢT",
        table(["Lượt", "Đồng hồ", "V0", "MSPTDfast v2", "Số giây thuộc cửa sổ đồng thuận của MSPTD"], trial_rows),
        "", "MSPTDFAST V2 TRƯỚC VÀ SAU KIỂM TRA CHẤT LƯỢNG",
        f"- {sum(counts.values())} cửa sổ. Cửa sổ cần ít nhất {MIN_INTERVALS} khoảng đỉnh.",
        "- " + ", ".join(f"{k} {v}" for k, v in counts.items()),
        table(["Lượt", "Bắt đầu (s)", "Đỉnh tìm được", "Khoảng đều %", "BPM giữ", "Trạng thái"], msptd_rows),
        "",
    ]), encoding="utf-8")


if __name__ == "__main__":
    main()
