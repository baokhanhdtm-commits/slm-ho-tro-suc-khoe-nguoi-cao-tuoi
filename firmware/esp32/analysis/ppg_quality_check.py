"""Estimate BPM from IR and report the agreement of Red and IR peaks in ESP32 PPG logs."""

import argparse
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import numpy as np

from ppg_peak_check import (
    EDGE_SECONDS,
    LOCKOUT_SECONDS,
    MATCH_SECONDS,
    SAMPLE_HZ,
    filter_ppg,
    hysteresis_peaks,
    match_peaks,
    prominent_peaks,
    read_ppg_log,
    strongest_frequency,
)


WINDOW_SECONDS = 30
MIN_WINDOW_SAMPLES = round(0.99 * WINDOW_SECONDS * SAMPLE_HZ)
MAX_SAMPLE_GAP_MS = 50

# Detect changes in optical contact before the zero-phase filter can smear them.
CONTACT_LEVEL_TOLERANCE = 0.05
CONTACT_GUARD_MS = 100

# Initial bench-test thresholds for the existing IR peak detector.
MIN_PEAK_INTERVALS = 12
MAX_INTERVAL_DEVIATION = 0.25
MIN_REGULAR_INTERVAL_FRACTION = 0.80
MAX_BPM_DISAGREEMENT = 5.0


@dataclass(frozen=True)
class QualityResult:
    reasons: tuple[str, ...] = ()
    spectral_candidate_bpm: float | None = None
    interval_candidate_bpm: float | None = None
    interval_count: int = 0
    regular_interval_fraction: float | None = None
    bpm_disagreement: float | None = None
    duplicate_timestamps: int = 0
    contact_transition_ms: int | None = None
    window_start_ms: int | None = None
    window_end_ms: int | None = None

    @property
    def bpm(self):
        return None if self.reasons else self.interval_candidate_bpm

    @property
    def accepted_spectral_bpm(self):
        """Reproduce benchmarks that reported the spectral candidate after gating."""
        return None if self.reasons else self.spectral_candidate_bpm


@dataclass(frozen=True)
class PreparedPPGWindow:
    time: np.ndarray
    trace: np.ndarray
    valid: np.ndarray
    acquisition: QualityResult


@dataclass(frozen=True)
class RedCrossCheck:
    tolerance_ms: int = round(1000 * MATCH_SECONDS)
    ir_peak_count: int | None = None
    red_peak_count: int | None = None
    matched_peak_count: int | None = None
    reason: str | None = None


def stable_contact_samples(levels, reference):
    """Return the per-sample stability mask relative to the contact-window baseline."""
    baseline = np.median(levels[reference], axis=0)
    if np.any(baseline <= 0):
        return None
    return np.all(np.abs(levels - baseline) <= CONTACT_LEVEL_TOLERANCE * baseline, axis=1)


def prepare_window(samples, metadata, *, channel="ir"):
    channel_index = {"red": 0, "ir": 1}[channel]
    # The capture marker indicates finger presence. The stability mask below
    # independently checks the raw optical levels in the selected window.
    contact = metadata.get("contact_start_ms", metadata.get("contact_detected_ms"))
    release = metadata.get("finger_release_ms")
    end_marker = release if release is not None else metadata.get("capture_end_ms")
    if contact is None or end_marker is None:
        return QualityResult(reasons=("missing_contact_or_release_marker",))

    contact_ms = int(contact)
    release_ms = int(end_marker)
    window_ms = 1000 * WINDOW_SECONDS
    if contact_ms > release_ms - window_ms:
        return QualityResult(reasons=("less_than_30_seconds_of_finger_contact",))

    ticks = samples[:, 0]
    levels = samples[:, 1:]
    reference = (ticks >= release_ms - window_ms) & (ticks < release_ms)
    reference_ticks = ticks[reference]
    if len(reference_ticks) < MIN_WINDOW_SAMPLES:
        return QualityResult(reasons=("insufficient_ppg_samples",))
    if release_ms - reference_ticks[-1] > MAX_SAMPLE_GAP_MS:
        return QualityResult(reasons=("ppg_timestamp_discontinuity",))

    stable = stable_contact_samples(levels, reference)
    if stable is None:
        return QualityResult(reasons=("invalid_contact_baseline",))
    stable_in_reference = np.flatnonzero(stable[reference])
    if not len(stable_in_reference):
        return QualityResult(reasons=("unstable_raw_contact_in_window",))

    # The recorded release confirms the loss of contact. Backtrack over its
    # trailing out-of-range samples to find where the raw signal first changed.
    after_last_stable = stable_in_reference[-1] + 1
    transition_ms = None
    if release is not None and after_last_stable < len(reference_ticks):
        transition_ms = int(reference_ticks[after_last_stable])
    end_ms = (transition_ms if transition_ms is not None else release_ms) - CONTACT_GUARD_MS
    start_ms = end_ms - window_ms
    timing = {
        "contact_transition_ms": transition_ms,
        "window_start_ms": start_ms,
        "window_end_ms": end_ms,
    }
    if contact_ms > start_ms:
        return QualityResult(reasons=("less_than_30_seconds_of_finger_contact",), **timing)

    window = (ticks >= start_ms) & (ticks < end_ms)
    window_ticks = ticks[window]
    channel_levels = levels[window, channel_index]
    if len(window_ticks) < MIN_WINDOW_SAMPLES:
        return QualityResult(reasons=("insufficient_ppg_samples",), **timing)

    gaps = np.diff(window_ticks)
    if (
        window_ticks[0] - start_ms > MAX_SAMPLE_GAP_MS
        or end_ms - window_ticks[-1] > MAX_SAMPLE_GAP_MS
        or np.any(gaps < 0)
        or np.any(gaps > MAX_SAMPLE_GAP_MS)
    ):
        return QualityResult(reasons=("ppg_timestamp_discontinuity",), **timing)
    if not np.all(stable[window]):
        return QualityResult(reasons=("unstable_raw_contact_in_window",), **timing)

    duplicate_count = int(np.count_nonzero(gaps == 0))
    if duplicate_count:
        window_ticks, groups, counts = np.unique(
            window_ticks, return_inverse=True, return_counts=True
        )
        channel_levels = np.bincount(groups, weights=channel_levels) / counts
        if len(window_ticks) < MIN_WINDOW_SAMPLES:
            return QualityResult(
                reasons=("insufficient_ppg_samples",), duplicate_timestamps=duplicate_count,
                **timing,
            )
    if np.ptp(channel_levels) == 0:
        return QualityResult(
            reasons=(f"flat_{channel}_signal",), duplicate_timestamps=duplicate_count, **timing,
        )

    time = (window_ticks - ticks[0]) / 1000
    grid, filtered = filter_ppg(time, channel_levels[:, None])
    valid = (grid >= grid[0] + EDGE_SECONDS) & (grid < grid[-1] - EDGE_SECONDS)
    acquisition = QualityResult(duplicate_timestamps=duplicate_count, **timing)
    return PreparedPPGWindow(grid, filtered[:, 0], valid, acquisition)


def two_threshold_peaks(values, valid, lockout_samples):
    """Return the peak indices for the two-threshold comparison baseline."""
    return hysteresis_peaks(values, valid, lockout_samples)[0]


def negative_two_threshold_peaks(values, valid, lockout_samples):
    return two_threshold_peaks(-values, valid, lockout_samples)


def evaluate_window(window, peak_detector=prominent_peaks, *, min_intervals=MIN_PEAK_INTERVALS):
    if isinstance(window, QualityResult):
        return window

    spectral_bpm = float(60 * strongest_frequency(window.trace[window.valid]))
    selected = peak_detector(window.trace, window.valid, round(LOCKOUT_SECONDS * SAMPLE_HZ))
    intervals = np.diff(window.time[selected])
    if len(intervals) < min_intervals:
        return replace(
            window.acquisition,
            reasons=("too_few_ir_peak_intervals",), spectral_candidate_bpm=spectral_bpm,
            interval_count=len(intervals),
        )

    median_interval = np.median(intervals)
    interval_bpm = float(60 / median_interval)
    regular_fraction = float(np.mean(
        np.abs(intervals - median_interval) <= MAX_INTERVAL_DEVIATION * median_interval
    ))
    disagreement = abs(spectral_bpm - interval_bpm)
    reasons = []
    if regular_fraction < MIN_REGULAR_INTERVAL_FRACTION:
        reasons.append("ir_peak_intervals_irregular")
    if disagreement > MAX_BPM_DISAGREEMENT:
        reasons.append("spectral_and_interval_bpm_disagree")

    return replace(
        window.acquisition,
        reasons=tuple(reasons), spectral_candidate_bpm=spectral_bpm,
        interval_candidate_bpm=interval_bpm, interval_count=len(intervals),
        regular_interval_fraction=regular_fraction, bpm_disagreement=disagreement,
    )


def evaluate_log(path, *, peak_detector=prominent_peaks):
    return evaluate_window(prepare_window(*read_ppg_log(path)), peak_detector)


def cross_check_red(ir_window, red_window, ir_detector=two_threshold_peaks):
    for window in (ir_window, red_window):
        if isinstance(window, QualityResult):
            return RedCrossCheck(reason=window.reasons[0])

    # Both channels use the same timestamps and interpolation grid.
    lockout = round(LOCKOUT_SECONDS * SAMPLE_HZ)
    ir_peaks = ir_detector(ir_window.trace, ir_window.valid, lockout)
    red_peaks = two_threshold_peaks(red_window.trace, red_window.valid, lockout)
    return RedCrossCheck(
        ir_peak_count=len(ir_peaks),
        red_peak_count=len(red_peaks),
        matched_peak_count=len(match_peaks(red_peaks, ir_peaks)),
    )


def measure_log(path, *, peak_detector=two_threshold_peaks):
    samples, metadata = read_ppg_log(path)
    ir_window = prepare_window(samples, metadata)
    ir_quality = evaluate_window(ir_window, peak_detector)
    bpm = ir_quality.bpm

    red_window = prepare_window(samples, metadata, channel="red")
    red_check = cross_check_red(ir_window, red_window, peak_detector)
    return {
        "bpm": bpm,
        "bpm_source": "ir" if bpm is not None else None,
        **asdict(ir_quality),
        "red_cross_check": asdict(red_check),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--baseline", action="store_true", help="Compare with two-threshold peaks and spectral BPM")
    comparison.add_argument("--prominence", action="store_true", help="Compare with prominence peaks and spectral BPM")
    comparison.add_argument("--negative", action="store_true", help="Report interval BPM using IR troughs")
    parser.add_argument("logs", type=Path, nargs="+", help="RAW logs with contact and release markers")
    args = parser.parse_args()
    measuring = not (args.baseline or args.prominence)
    for path in args.logs:
        try:
            if measuring:
                detector = negative_two_threshold_peaks if args.negative else two_threshold_peaks
                result = measure_log(path, peak_detector=detector)
            else:
                detector = two_threshold_peaks if args.baseline else prominent_peaks
                report = evaluate_log(path, peak_detector=detector)
                result = {"bpm": report.accepted_spectral_bpm, **asdict(report)}
        except (OSError, ValueError) as error:
            result = {"bpm": None, "reasons": ["invalid_ppg_log"], "error": str(error)}
            if measuring:
                result["bpm_source"] = None
                result["red_cross_check"] = asdict(RedCrossCheck(reason="invalid_ppg_log"))
        print(json.dumps({"log": str(path), **result}))


if __name__ == "__main__":
    main()
