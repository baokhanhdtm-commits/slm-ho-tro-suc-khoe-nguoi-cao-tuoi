"""Compare PPG peak detectors on two ESP32 raw captures."""

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy import signal


SAMPLE_HZ = 100
BAND_HZ = (0.6, 5.0)
FFT_BAND_HZ = (0.7, 3.5)
LOCKOUT_SECONDS = 0.50
MATCH_SECONDS = 0.15
EDGE_SECONDS = 1
PROMINENCE_WINDOW_SECONDS = 1.5
MIN_PROMINENCE_MAD_SCALE = 0.75


def read_ppg_log(path):
    rows = []
    metadata = {}
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if line.startswith("# "):
                key, separator, value = line[2:].strip().partition("=")
                if separator:
                    metadata[key] = value
                continue
            fields = line.rstrip().split(",")
            if len(fields) == 17 and fields[0] == "RAW" and fields[4] == "1":
                try:
                    rows.append([int(fields[i]) for i in (5, 6, 7)])
                except ValueError:
                    continue
    if not rows:
        raise ValueError(f"No valid PPG samples in {path}")
    return np.asarray(rows), metadata


def filter_ppg(time, levels):
    grid = np.arange(
        int(np.ceil(time[0] * SAMPLE_HZ)),
        int(np.floor(time[-1] * SAMPLE_HZ)) + 1,
    ) / SAMPLE_HZ
    regular = np.column_stack([np.interp(grid, time, column) for column in levels.T])
    sos = signal.butter(3, BAND_HZ, "bandpass", fs=SAMPLE_HZ, output="sos")
    return grid, signal.sosfiltfilt(sos, regular, axis=0)


def read_ppg(path, start=None, stop=None):
    samples, _ = read_ppg_log(path)
    time = (samples[:, 0] - samples[0, 0]) / 1000
    chosen = (time >= (0 if start is None else start)) & (
        time < (np.inf if stop is None else stop)
    )
    time, levels = time[chosen], samples[chosen, 1:]
    if len(time) < 3 * SAMPLE_HZ:
        raise ValueError(f"Selected interval is shorter than three seconds in {path}")
    steps = np.diff(time)
    if np.any(steps <= 0) or np.any(steps > 0.05):
        raise ValueError(f"Selected interval has a timestamp discontinuity in {path}")
    grid, filtered = filter_ppg(time, levels)
    return len(levels), grid, filtered


def keep_spaced_peaks(candidates, scores, lockout_samples):
    selected = []
    for index in np.argsort(-scores, kind="stable"):
        peak = candidates[index]
        if all(abs(peak - other) >= lockout_samples for other in selected):
            selected.append(peak)
    return np.array(sorted(selected), dtype=int)


def hysteresis_peaks(values, valid, lockout_samples):
    # Adapt the two thresholds from the DSP pulse.c detector to optical ADC data.
    center = np.median(values[valid])
    scale = 1.4826 * np.median(np.abs(values[valid] - center))
    if scale <= 0:
        return np.empty(0, dtype=int), 0
    high = center + 0.60 * scale
    low = center - 0.15 * scale
    return threshold_peaks(values, valid, low, high, lockout_samples, values)


def threshold_peaks(values, valid, low, high, lockout_samples, scores):
    high = np.broadcast_to(high, values.shape)
    above_low = np.r_[False, values > low, False]
    boundaries = np.flatnonzero(above_low[1:] != above_low[:-1])
    candidates = []
    for start, stop in boundaries.reshape(-1, 2):
        peak = start + int(np.argmax(values[start:stop]))
        if valid[peak] and values[peak] >= high[peak]:
            candidates.append(peak)

    candidates = np.asarray(candidates, dtype=int)
    selected = keep_spaced_peaks(candidates, scores[candidates], lockout_samples)
    return selected, len(candidates) - len(selected)


def prominent_peaks(values, valid, lockout_samples):
    """Choose each local maximum by prominence before applying the lockout."""
    evaluated = values[valid]
    center = np.median(evaluated)
    scale = 1.4826 * np.median(np.abs(evaluated - center))
    if scale <= 0:
        return np.empty(0, dtype=int)

    # Center the prominence calculation on each peak so a distant baseline
    # shift does not set the peak's height above the adjacent valleys.
    half_window = round(PROMINENCE_WINDOW_SECONDS * SAMPLE_HZ / 2)
    candidates, properties = signal.find_peaks(
        values, prominence=MIN_PROMINENCE_MAD_SCALE * scale, wlen=2 * half_window + 1,
    )
    eligible = valid[candidates]
    return keep_spaced_peaks(
        candidates[eligible], properties["prominences"][eligible], lockout_samples,
    )


def match_peaks(red, infrared):
    pairs = []
    i = j = 0
    tolerance = round(MATCH_SECONDS * SAMPLE_HZ)
    while i < len(red) and j < len(infrared):
        delta = infrared[j] - red[i]
        if abs(delta) <= tolerance:
            pairs.append((red[i], infrared[j]))
            i += 1
            j += 1
        elif delta < 0:
            j += 1
        else:
            i += 1
    return np.asarray(pairs, dtype=int).reshape(-1, 2)


def strongest_frequency(values):
    size = max(len(values), 4096)
    frequencies, power = signal.periodogram(values, SAMPLE_HZ, window="hann", nfft=size)
    band = (frequencies >= FFT_BAND_HZ[0]) & (frequencies <= FFT_BAND_HZ[1])
    return frequencies[band][np.argmax(power[band])]


def compare(path, start=None, stop=None):
    count, time, filtered = read_ppg(path, start, stop)
    valid = (time >= time[0] + EDGE_SECONDS) & (time < time[-1] - EDGE_SECONDS)
    previous = []
    selected = []
    suppressed = []
    for values in filtered.T:
        candidates, _ = signal.find_peaks(
            values, distance=40, prominence=0.55 * np.std(values[valid])
        )
        previous.append(candidates[valid[candidates]])
        kept, rejected = hysteresis_peaks(values, valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
        selected.append(kept)
        suppressed.append(rejected)
    centers = np.median(filtered[valid], axis=0)
    scales = 1.4826 * np.median(np.abs(filtered[valid] - centers), axis=0)
    if np.any(scales <= 0):
        raise ValueError(f"Selected interval has a flat PPG channel in {path}")
    normalized = (filtered - centers) / scales
    common = np.mean(normalized, axis=1)
    common_peaks, common_suppressed = hysteresis_peaks(
        common, valid, round(LOCKOUT_SECONDS * SAMPLE_HZ)
    )
    return {
        "path": path,
        "count": count,
        "time": time,
        "filtered": filtered,
        "valid": valid,
        "previous": previous,
        "selected": selected,
        "suppressed": suppressed,
        "old_pairs": match_peaks(*previous),
        "pairs": match_peaks(*selected),
        "normalized": normalized,
        "common": common,
        "common_peaks": common_peaks,
        "common_suppressed": common_suppressed,
    }


def print_result(label, result):
    time = result["time"]
    filtered = result["filtered"]
    valid = result["valid"]
    frequencies = [strongest_frequency(values[valid]) for values in filtered.T]
    print(f"{label}: {result['path'].name}; {result['count']} samples")
    print(f"  interval={time[0]:.2f}-{time[-1]:.2f}s; "
          f"evaluated={time[valid][0]:.2f}-{time[valid][-1]:.2f}s")
    print(f"  old Red/IR={list(map(len, result['previous']))}; pairs={len(result['old_pairs'])}")
    print(f"  new Red/IR={list(map(len, result['selected']))}; pairs={len(result['pairs'])}; "
          f"removed by lockout={result['suppressed']}")
    print(f"  FFT Red/IR={frequencies[0]:.3f}/{frequencies[1]:.3f} Hz")
    print(f"  Red/IR correlation={np.corrcoef(filtered[valid].T)[0, 1]:.3f}")
    common_peaks = result["common_peaks"]
    print(f"  common signal peaks={len(common_peaks)}; "
          f"removed by lockout={result['common_suppressed']}")
    if len(common_peaks) >= 2:
        intervals = np.diff(time[common_peaks])
        print(f"  common peak intervals: median={np.median(intervals):.3f}s; "
              f"min={intervals.min():.3f}s; max={intervals.max():.3f}s")
        print("  intervals in seconds:", np.round(intervals, 3).tolist())


def draw_comparison(reference, repeat, output):
    fig, axes = plt.subplots(2, 1, figsize=(12, 7), layout="constrained")
    fig.suptitle("Đối chiếu đỉnh PPG giữa hai lượt đo", fontsize=16, fontweight="bold")
    for ax, title, result in zip(
        axes, ("Đoạn tham chiếu 16–30 giây", "Lượt đo giữ nguyên ngón tay"), (reference, repeat)
    ):
        time = result["time"]
        values = result["normalized"]
        valid = result["valid"]
        for channel, label, color in ((0, "Red", "#a73138"), (1, "IR", "#225b84")):
            ax.plot(time, values[:, channel], color=color, linewidth=0.8, alpha=0.6, label=label)
        common = result["common"]
        kept = result["common_peaks"]
        ax.plot(time, common, color="#26282a", linewidth=1.2, label="Tín hiệu chung")
        ax.scatter(time[kept], common[kept], color="#26282a", s=20, zorder=4)
        ax.axvspan(time[0], time[valid][0], color="#dce1e6")
        ax.axvspan(time[valid][-1], time[-1], color="#dce1e6")
        ax.set(xlim=(time[0], time[-1]), ylabel="Biên độ đã chuẩn hóa", xlabel="Thời gian trong log (s)")
        ax.set_title(title, loc="left", fontweight="bold")
        ax.grid(alpha=0.23)
        ax.legend(frameon=False, loc="upper right", ncol=3)
    fig.supxlabel("Chấm đen là đỉnh ứng viên sau khi áp dụng hai ngưỡng và khoảng khóa.", fontsize=9)
    fig.savefig(output, dpi=160)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference_log", type=Path)
    parser.add_argument("repeat_log", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    reference = compare(args.reference_log, 16, 30)
    repeat = compare(args.repeat_log)
    print_result("Reference", reference)
    print_result("Repeat", repeat)
    draw_comparison(reference, repeat, args.output)


if __name__ == "__main__":
    main()
