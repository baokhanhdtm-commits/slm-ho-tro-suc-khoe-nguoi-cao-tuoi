"""Offline V0–V5 ablation on MAX30102 and public pulse/ECG records."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.io import loadmat, savemat
from scipy.signal import find_peaks

from bidmc_ppg_benchmark import prepare_pleth, read_checksums
from ppg_low_hr_benchmark import ptt_pleth, sitting_record
from ppg_peak_check import (
    LOCKOUT_SECONDS, MATCH_SECONDS, SAMPLE_HZ, keep_spaced_peaks, match_peaks,
    read_ppg_log, strongest_frequency, threshold_peaks,
)
from ppg_periodicity import lag_correlation
from ppg_periodicity_benchmark import number, table
from ppg_quality_check import (
    MAX_BPM_DISAGREEMENT, MAX_INTERVAL_DEVIATION, MIN_REGULAR_INTERVAL_FRACTION,
    PreparedPPGWindow, QualityResult, evaluate_window, negative_two_threshold_peaks,
    prepare_window, two_threshold_peaks,
)


SAMPLES_PER_WINDOW = 10 * SAMPLE_HZ
STEP = 5 * SAMPLE_HZ
MIN_INTERVALS = 6
MIN_COVERAGE_SAMPLES = 15 * SAMPLE_HZ
GLOBAL_LOCKOUT = round(LOCKOUT_SECONDS * SAMPLE_HZ)
SPECTRAL_TOLERANCE = 5.0
LOCAL_CONTEXT = 3 * SAMPLE_HZ + 1
MIN_ACF = 0.40
RELATIVE_LOCKOUT = 0.60
MAX_IMPULSE_MAD = 12.0
MSPTD_NAME = "MSPTDfast v2"
V0_NEGATIVE = "V0-Negative"
MSPTD_FILES = {
    "msptdfastv2_beat_detector.m": "39f5010f1d485f2dc180bffbbe662dc9bd16e8116bd1ae630761f1e2b58bcabd",
    "tidy_beats.m": "600955a9979ffb50bf48f70030a6e395fafe1d983a2ab74b1a79931848e358b6",
}
VERSIONS = ("V0", "V1", "V2", "V3", "V4", "V5", MSPTD_NAME)
PTT_HOLDOUT = (2, 4, 5, 6, 8)
PTT_PREVIOUS = (1, 3, 7, 9, 10, 11, 12, 13, 14, 16, 19)


@dataclass(frozen=True)
class Trial:
    name: str
    ir: PreparedPPGWindow | QualityResult
    red: PreparedPPGWindow | None
    reference: float | None
    beat_regions: tuple


@dataclass(frozen=True)
class Window:
    start: int
    stop: int
    peaks: np.ndarray
    bpm: float | None
    spectral_bpm: float
    regular_fraction: float
    reason: str | None = None
    red_matches: int | None = None


@dataclass(frozen=True)
class Result:
    bpm: float | None
    covered_samples: int
    valid_samples: int
    peaks: np.ndarray
    first_output_s: float | None
    windows: tuple[Window, ...] = ()


def scheduled_windows(prepared):
    if isinstance(prepared, QualityResult):
        return ()
    valid = np.flatnonzero(prepared.valid)
    return tuple((start, start + SAMPLES_PER_WINDOW)
                 for start in range(valid[0], valid[-1] - SAMPLES_PER_WINDOW + 2, STEP))


def local_thresholds(trace):
    padded = np.pad(trace, LOCAL_CONTEXT // 2, mode="reflect")
    surrounding = sliding_window_view(padded, LOCAL_CONTEXT)
    center = np.median(surrounding, axis=-1)
    scale = 1.4826 * np.median(np.abs(surrounding - center[:, None]), axis=-1)
    scale = np.maximum(scale, np.finfo(float).eps)
    return center - 0.15 * scale, center + 0.60 * scale, (trace - center) / scale


def adaptive_lockout(trace, seed_peaks):
    if len(seed_peaks) < 3:
        return GLOBAL_LOCKOUT
    seed = np.median(np.diff(seed_peaks))
    lags = np.arange(49, 145)
    acf = np.array([lag_correlation(trace, lag) for lag in lags])
    maxima, _ = find_peaks(acf, height=MIN_ACF)
    # Without a plausible one-beat period, keep the fixed spacing. This also
    # avoids treating an isolated ACF maximum at a harmonic as the pulse rate.
    plausible = maxima[np.abs(lags[maxima] - seed) <= 0.20 * seed]
    if not len(plausible):
        return GLOBAL_LOCKOUT
    index = plausible[np.argmax(acf[plausible])]
    return round(RELATIVE_LOCKOUT * lags[index])


def window_metrics(trace, peaks):
    spectral = float(60 * strongest_frequency(trace))
    intervals = np.diff(peaks) / SAMPLE_HZ
    if len(intervals) < MIN_INTERVALS:
        return None, spectral, 0.0, "too_few_intervals"
    median = np.median(intervals)
    regular = float(np.mean(np.abs(intervals - median) <= MAX_INTERVAL_DEVIATION * median))
    if regular < MIN_REGULAR_INTERVAL_FRACTION:
        return None, spectral, regular, "irregular_intervals"
    return float(60 / median), spectral, regular, None


def quality_reason(trace, peaks, bpm, red_trace):
    center = np.median(trace)
    scale = 1.4826 * np.median(np.abs(trace - center))
    if scale <= 0 or np.max(np.abs(trace - center)) > MAX_IMPULSE_MAD * scale:
        return "ir_impulse", None
    if red_trace is None:
        return None, None
    valid = np.ones(len(red_trace), dtype=bool)
    red_peaks = local_peaks(red_trace, valid, adaptive=False)
    red_bpm, _, _, _ = window_metrics(red_trace, red_peaks)
    matched = len(match_peaks(red_peaks, peaks))
    if red_bpm is not None and abs(red_bpm - bpm) > MAX_BPM_DISAGREEMENT and 2 * matched < len(peaks):
        return "red_ir_disagreement", matched
    return None, matched


def local_peaks(trace, valid, adaptive):
    low, high, scores = local_thresholds(trace)
    seed, _ = threshold_peaks(trace, valid, low, high, GLOBAL_LOCKOUT, scores)
    lockout = adaptive_lockout(trace, seed) if adaptive else GLOBAL_LOCKOUT
    if lockout == GLOBAL_LOCKOUT:
        return seed
    return threshold_peaks(trace, valid, low, high, lockout, scores)[0]


def score_window(trial, start, stop, version, comparison_peaks=None):
    trace = trial.ir.trace[start:stop]
    valid = np.ones(len(trace), dtype=bool)
    if version == MSPTD_NAME:
        peaks = comparison_peaks
    elif version in ("V1", "V2"):
        peaks = two_threshold_peaks(trace, valid, GLOBAL_LOCKOUT)
    else:
        peaks = local_peaks(trace, valid, adaptive=version in ("V4", "V5"))
    bpm, spectral, regular, reason = window_metrics(trace, peaks)
    red_matches = None
    if bpm is not None and version == "V1" and abs(spectral - bpm) > SPECTRAL_TOLERANCE:
        reason = "spectral_disagreement"
    if bpm is not None and version == "V5":
        red = None if trial.red is None else trial.red.trace[start:stop]
        reason, red_matches = quality_reason(trace, peaks, bpm, red)
    return Window(start, stop, peaks + start, bpm if reason is None else None,
                  spectral, regular, reason, red_matches)


def consensus(windows):
    accepted = sorted((w for w in windows if w.bpm is not None), key=lambda w: w.bpm)
    groups = [[w for w in accepted[i:] if w.bpm - first.bpm <= MAX_BPM_DISAGREEMENT]
              for i, first in enumerate(accepted)]
    return max(groups, key=lambda group: (len(group), sum(w.regular_fraction for w in group)), default=[])


def coverage(group, size):
    covered = np.zeros(size, dtype=bool)
    for window in group:
        covered[window.start:window.stop] = True
    return int(np.count_nonzero(covered))


def evaluate_trial(trial, version, comparison):
    empty = np.empty(0, dtype=int)
    if isinstance(trial.ir, QualityResult):
        return Result(None, 0, 0, empty, None)
    valid_count = int(np.count_nonzero(trial.ir.valid))
    if version in ("V0", V0_NEGATIVE):
        detector = negative_two_threshold_peaks if version == V0_NEGATIVE else two_threshold_peaks
        quality = evaluate_window(trial.ir, detector)
        if quality.bpm is None:
            return Result(None, 0, valid_count, empty, None)
        peaks = detector(trial.ir.trace, trial.ir.valid, GLOBAL_LOCKOUT)
        return Result(quality.bpm, valid_count, valid_count, peaks, 30.0)

    windows = tuple(score_window(trial, start, stop, version, comparison.get((trial.name, start)))
                    for start, stop in scheduled_windows(trial.ir))
    size = len(trial.ir.trace)
    first = next((w.stop / SAMPLE_HZ for i, w in enumerate(windows, 1)
                  if coverage(consensus(windows[:i]), size) >= MIN_COVERAGE_SAMPLES), None)
    group = consensus(windows)
    covered = coverage(group, size)
    if covered < MIN_COVERAGE_SAMPLES:
        return Result(None, covered, valid_count, empty, first, windows)
    candidates = np.unique(np.concatenate([w.peaks for w in group]))
    peaks = keep_spaced_peaks(candidates, trial.ir.trace[candidates], round(0.30 * SAMPLE_HZ))
    return Result(float(np.median([w.bpm for w in group])), covered, valid_count, peaks, first, windows)


def read_development(manifest, labels_path):
    labels = json.loads(labels_path.read_text(encoding="utf-8"))["trials"]
    for entry in json.loads(manifest.read_text(encoding="utf-8")):
        samples, metadata = read_ppg_log(manifest.parent / entry["log"])
        trial_id = entry["id"]
        regions = tuple((seg["start_s"], seg["end_s"], np.asarray(seg["peaks_s"]))
                        for seg in labels.get(trial_id, {}).get("segments", ()))
        ir = prepare_window(samples, metadata)
        red = prepare_window(samples, metadata, channel="red")
        if isinstance(red, QualityResult):
            red = None
        yield Trial(trial_id, ir, red, entry["watch_bpm"], regions)


def calibration_lag(pleth, rate, ecg_times):
    calibration = prepare_pleth(pleth[:30 * rate], 0, 30, rate)
    if isinstance(calibration, QualityResult):
        raise ValueError("PPG is unavailable for ECG–PPG lag calibration")
    offsets = np.arange(10, 61)
    r_samples = np.rint(ecg_times[(ecg_times >= 2) & (ecg_times < 27)] * SAMPLE_HZ).astype(int)
    if len(r_samples) < 8:
        raise ValueError("Too few annotated ECG beats for lag calibration")
    template = np.median(calibration.trace[r_samples[:, None] + offsets], axis=0)
    return float(offsets[np.argmax(template)] / SAMPLE_HZ)


def read_ptt(directory, subjects, *, bpm_range=None):
    checksums = read_checksums(directory)
    lags = {}
    trials = []
    for subject in subjects:
        name = f"s{subject}_sit"
        specs, rate, frames, ecg = sitting_record(directory, name, checksums)
        pleth = ptt_pleth(directory, name, specs, frames, checksums)
        lag = calibration_lag(pleth, rate, ecg)
        lags[name] = lag
        predicted_ppg = ecg + lag
        for start in range(30, frames // rate - 29, 30):
            end = start + 30
            event_times = predicted_ppg[(predicted_ppg >= start + 1) & (predicted_ppg < end - 1)] - start
            if len(event_times) < 2:
                continue
            bpm = float(60 / np.median(np.diff(event_times)))
            if bpm_range is not None and not bpm_range[0] <= round(bpm, 1) <= bpm_range[1]:
                continue
            ir = prepare_pleth(pleth[start * rate:end * rate], start, end, rate)
            trials.append(Trial(f"{name}/{start}", ir, None, bpm, ((1.0, 29.0, event_times),)))
    return trials, lags


def run_msptd(trials, source, matlab, workdir):
    for filename, checksum in MSPTD_FILES.items():
        if sha256((source / filename).read_bytes()).hexdigest() != checksum:
            raise ValueError(f"{filename} does not match the pinned PPG-beats v.2.3 file")
    windows = [(trial.name, start, trial.ir.trace[start:stop]) for trial in trials
               for start, stop in scheduled_windows(trial.ir)]
    if not windows:
        return {}
    workdir.mkdir(parents=True, exist_ok=True)
    input_file = workdir / "msptd_input.mat"
    output_file = workdir / "msptd_output.mat"
    savemat(input_file, {"signals": np.stack([trace for _, _, trace in windows])}, do_compression=True)
    # MATLAB paths use escaped single quotes to handle spaces or apostrophes.
    source_argument = str(source.resolve()).replace("'", "''")
    input_argument = str(input_file.resolve()).replace("'", "''")
    output_argument = str(output_file.resolve()).replace("'", "''")
    command = (f"addpath('{source_argument}'); load('{input_argument}'); "
               "p=cell(size(signals,1),1); for i=1:size(signals,1), "
               f"p{{i}}=msptdfastv2_beat_detector(signals(i,:),{SAMPLE_HZ}); end; "
               f"save('{output_argument}','p','-v7');")
    subprocess.run([str(matlab), "-batch", command, "-wait"], check=True, timeout=180)
    result = loadmat(output_file)["p"].ravel()
    peaks = {}
    for (name, start, trace), indices in zip(windows, result, strict=True):
        zero_based = np.unique(indices.ravel().astype(int) - 1)
        if np.any((zero_based < 0) | (zero_based >= len(trace))):
            raise ValueError("MSPTDfast produced an out-of-range sample index")
        peaks[name, start] = zero_based
    return peaks


def beat_counts(trial, result):
    predictions = result.peaks / SAMPLE_HZ
    tp = fp = fn = 0
    for left, right, reference in trial.beat_regions:
        inside = predictions[(predictions >= left) & (predictions < right)]
        matched = len(match_peaks(np.rint(inside * SAMPLE_HZ), np.rint(reference * SAMPLE_HZ)))
        tp += matched
        fp += len(inside) - matched
        fn += len(reference) - matched
    return tp, fp, fn


def fraction(numerator, denominator):
    return None if denominator == 0 else numerator / denominator


def percent(value):
    return number(None if value is None else 100 * value, 1)


def paired_mae(trials, results, baseline):
    paired = [(abs(row.bpm - t.reference), abs(baseline[t.name].bpm - t.reference))
              for t in trials if t.reference is not None and (row := results[t.name]).bpm is not None
              and baseline[t.name].bpm is not None]
    if not paired:
        return "—"
    both, original = np.mean(paired, axis=0)
    return f"{len(paired)} | {number(original, 2)} → {number(both, 2)}"


def metrics(trials, results, baseline):
    rows = list(results.values())
    errors = np.array([abs(results[t.name].bpm - t.reference) for t in trials
                       if t.reference is not None and results[t.name].bpm is not None])
    tp, fp, fn = np.sum([beat_counts(t, results[t.name]) for t in trials], axis=0)
    opened = [r.first_output_s for r in rows if r.first_output_s is not None]
    return [
        f"{sum(r.bpm is not None for r in rows)}/{len(trials)}",
        percent(fraction(sum(r.covered_samples for r in rows), sum(r.valid_samples for r in rows))),
        number(np.mean(errors) if errors.size else None, 2),
        number(np.sqrt(np.mean(errors ** 2)) if errors.size else None, 2),
        str(int(np.count_nonzero(errors > 5))), str(int(np.count_nonzero(errors > 10))),
        percent(fraction(tp, tp + fp)), percent(fraction(tp, tp + fn)),
        percent(fraction(2 * tp, 2 * tp + fp + fn)), str(tp + fn),
        number(np.median(opened) if opened else None), paired_mae(trials, results, baseline),
    ]


def summarize_set(title, trials, methods):
    return [title, table(
        ["Phiên bản", "Có BPM", "Phủ %", "MAE", "RMSE", ">5", ">10",
         "P %", "R %", "F1 %", "Nhãn đỉnh", "Đợi (s)", "N giao | MAE V0 → mới"],
        [[version, *metrics(trials, methods[version], methods["V0"])] for version in VERSIONS],
    )]


def report(development, holdout, low_hr, dev_results, ptt_results, low_hr_results, lags, labels):
    rows = [[t.name, number(t.reference, 0), *[number(dev_results[v][t.name].bpm, 2) for v in VERSIONS]]
            for t in development]
    rejected = [[v, ", ".join(f"{key} ({val})" for key, val in Counter(
        w.reason for row in dev_results[v].values() for w in row.windows if w.reason
    ).most_common()) or "—"] for v in VERSIONS if v != "V0"]
    return "\n".join([
        "THỰC NGHIỆM BÓC TÁCH V0–V5 CHO MAX30102",
        "- V0 gọi bộ phân tích hiện tại và lấy BPM từ trung vị khoảng IR.",
        "- V1 giữ hai ngưỡng, đưa cửa sổ xuống 10 s, bước trượt 5 s và yêu cầu ít nhất 6 khoảng đỉnh. V1 giữ ngưỡng lệch phổ 5 BPM để bóc tách tác động ở V2.",
        "- V2 dùng phổ để ghi chẩn đoán. V3 thêm ngưỡng trung vị/MAD cục bộ 3 s. V4 chọn khoảng cách từ 0,6 chu kỳ ACF nếu r ≥0,40 và chu kỳ phù hợp với khoảng đỉnh sơ bộ.",
        "- V5 thêm kiểm tra xung IR và đối chiếu Red–IR khi Red tự đủ đều. PTT dùng tín hiệu PPG đơn kênh, vì vậy chỉ kiểm tra thành phần xung IR trong V5.",
        "- Đối chứng chạy mã MATLAB PPG-beats v.2.3 chính chủ trên từng cửa sổ 10 s, sau đó dùng điều kiện và cách tổng hợp của V2.",
        "- V1–V5 và đối chứng cần ít nhất 15 s tín hiệu duy nhất từ nhóm cửa sổ có BPM cách nhau tối đa 5. Tỷ lệ thời gian phủ tính theo hợp các cửa sổ, kể cả nhóm có độ phủ chưa đủ để xuất BPM cho lượt.",
        "- MAE/RMSE và sai lệch >5/>10 tính trên các lượt xuất BPM. Cột cuối so sánh MAE trên chính các lượt cả hai phương án cùng có đầu ra.",
        f"- P/R/F1 tính theo cặp một-một trong dung sai {int(MATCH_SECONDS * 1000)} ms. Tính các nhịp bị bỏ vì cửa sổ bị loại là FN. Nhãn trực quan MAX30102 chỉ có trên đoạn rõ của R04.",
        "- Đợi (s) là trung vị thời điểm cửa sổ đầu tiên đủ điều kiện trên replay ngoại tuyến, tính từ đầu cửa sổ 30 s. Bộ lọc hai chiều có dữ liệu tương lai trong replay.",
        "", *summarize_set("10 LƯỢT MAX30102 PHÁT TRIỂN — ĐỒNG HỒ THAM CHIẾU TỪNG LƯỢT", development, dev_results),
        "", *summarize_set("PTT TƯ THẾ NGỒI — NĂM NGƯỜI CHƯA DÙNG Ở CÁC THỬ NGHIỆM TRƯỚC", holdout, ptt_results),
        f"- Dải BPM theo ECG của tập này {number(min(t.reference for t in holdout))}–{number(max(t.reference for t in holdout))}.",
        "- Hiệu chỉnh trễ ECG–PPG theo trung vị các dạng sóng PPG khóa theo ECG trong 30 s đầu từng bản ghi. Chấm các cửa sổ 30 s kế tiếp.",
        "- Độ trễ theo người (giây) " + ", ".join(f"{name} = {number(lag, 2)}" for name, lag in lags.items()),
        "", *summarize_set("PTT 53–70 BPM — PHÂN TÍCH BỔ SUNG TRÊN CÁC BẢN GHI ĐÃ DÙNG", low_hr, low_hr_results),
        "- Chọn cửa sổ theo ECG, độc lập với BPM ước lượng. Nhóm này đã xuất hiện trong các phân tích BPM trước.",
        "", "BPM TỪNG LƯỢT MAX30102", table(["Lượt", "Đồng hồ", *VERSIONS], rows),
        "", "LÝ DO LOẠI CỬA SỔ 10 GIÂY TRÊN MAX30102", table(["Phiên bản", "Lý do (số cửa sổ)"], rejected),
        "", "RÀ DẠNG SÓNG TỪNG LƯỢT", *(f"- {key}  {val['note']}" for key, val in labels.items()),
        "", "Nguồn PTT  https://physionet.org/content/pulse-transit-time-ppg/1.1.0/",
        "Nguồn đối chứng  https://github.com/peterhcharlton/ppg-beats/tree/v.2.3",
        "",
    ])


def write_details(path, groups):
    with path.open("w", encoding="utf-8") as stream:
        for group, trials, results in groups:
            for trial in trials:
                for version, method in results.items():
                    result = method[trial.name]
                    data = {
                        "group": group, "trial": trial.name, "version": version,
                        "reference_bpm": trial.reference, "bpm": result.bpm,
                        "valid_s": result.valid_samples / SAMPLE_HZ,
                        "covered_s": result.covered_samples / SAMPLE_HZ,
                        "first_output_s": result.first_output_s,
                        "peaks": result.peaks.tolist(), "tp_fp_fn": beat_counts(trial, result),
                        "windows": [{
                            "start_s": w.start / SAMPLE_HZ, "end_s": w.stop / SAMPLE_HZ,
                            "bpm": w.bpm, "spectral_bpm": w.spectral_bpm,
                            "regular_fraction": w.regular_fraction,
                            "reason": w.reason, "red_matches": w.red_matches,
                        } for w in result.windows],
                    }
                    stream.write(json.dumps(data) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("ptt_records", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--matlab", default="matlab")
    args = parser.parse_args()
    labels_path = args.output / "peak_review_labels.json"
    labels = json.loads(labels_path.read_text(encoding="utf-8"))["trials"]
    development = list(read_development(args.manifest, labels_path))
    holdout, lags = read_ptt(args.ptt_records, PTT_HOLDOUT)
    low_hr, _ = read_ptt(args.ptt_records, PTT_PREVIOUS, bpm_range=(53, 70))
    with TemporaryDirectory(prefix="msptd_", dir=args.output.resolve()) as temporary:
        comparison = run_msptd(
            development + holdout + low_hr, args.output / "reference",
            args.matlab, Path(temporary),
        )
    print(f"MSPTDfast v2 executed on {len(comparison)} windows", flush=True)
    dev_results = {v: {t.name: evaluate_trial(t, v, comparison) for t in development} for v in VERSIONS}
    ptt_results = {v: {t.name: evaluate_trial(t, v, comparison) for t in holdout} for v in VERSIONS}
    low_hr_results = {v: {t.name: evaluate_trial(t, v, comparison) for t in low_hr} for v in VERSIONS}
    (args.output / "ablation_report.txt").write_text(
        report(development, holdout, low_hr, dev_results, ptt_results, low_hr_results, lags, labels),
        encoding="utf-8",
    )
    write_details(args.output / "ablation_details.jsonl", (
        ("max30102_development", development, dev_results), ("ptt_holdout", holdout, ptt_results),
        ("ptt_prior_53_70", low_hr, low_hr_results),
    ))


if __name__ == "__main__":
    main()
