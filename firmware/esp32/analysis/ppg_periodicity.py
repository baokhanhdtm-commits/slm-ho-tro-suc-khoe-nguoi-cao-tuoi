"""Experimental IR periodicity check for a prepared, stable-contact window."""

from dataclasses import dataclass, replace
from itertools import combinations

import numpy as np
from scipy.signal import find_peaks

from ppg_peak_check import SAMPLE_HZ
from ppg_quality_check import MAX_BPM_DISAGREEMENT, QualityResult


SEGMENT_COUNT = 4
MIN_AGREEING_SEGMENTS = 3
MIN_AUTOCORRELATION = 0.40
MAX_PERIOD_DEVIATION = 0.10
MIN_LAG_SECONDS = 0.50
MAX_LAG_SECONDS = 1.43


@dataclass(frozen=True)
class SegmentPeriod:
    start_s: float
    end_s: float
    period_s: float | None
    correlation: float | None


@dataclass(frozen=True)
class Periodicity:
    segments: tuple[SegmentPeriod, ...]
    agreeing_segments: tuple[int, ...]
    consensus_bpm: float | None


def lag_correlation(values, lag):
    earlier = values[:-lag] - np.mean(values[:-lag])
    later = values[lag:] - np.mean(values[lag:])
    scale = np.linalg.norm(earlier) * np.linalg.norm(later)
    return float(np.dot(earlier, later) / scale) if scale > 0 else 0.0


def measure_segment(time, values):
    first = round(MIN_LAG_SECONDS * SAMPLE_HZ)
    last = round(MAX_LAG_SECONDS * SAMPLE_HZ)
    # Add one lag at either end so only a local maximum, including at a search
    # boundary, can become a period candidate.
    lags = np.arange(first - 1, last + 2)
    correlations = np.array([lag_correlation(values, lag) for lag in lags])
    maxima, _ = find_peaks(correlations, height=(np.finfo(float).eps, None))
    if not len(maxima):
        return SegmentPeriod(float(time[0]), float(time[-1]), None, None)

    strongest = maxima[np.argmax(correlations[maxima])]
    return SegmentPeriod(
        float(time[0]), float(time[-1]), float(lags[strongest] / SAMPLE_HZ),
        float(correlations[strongest]),
    )


def find_agreeing_segments(segments):
    eligible = [i for i, segment in enumerate(segments)
                if segment.correlation is not None and segment.correlation >= MIN_AUTOCORRELATION]
    for count in range(len(eligible), 0, -1):
        groups = []
        for group in combinations(eligible, count):
            periods = np.array([segments[i].period_s for i in group])
            median = np.median(periods)
            if np.all(np.abs(periods - median) <= MAX_PERIOD_DEVIATION * median):
                groups.append(group)
        if groups:
            return max(groups, key=lambda group: sum(segments[i].correlation for i in group))
    return ()


def evaluate_periodicity(window, peak_result):
    if isinstance(window, QualityResult):
        return peak_result, Periodicity((), (), None)

    time = window.time - window.time[0]
    segments = tuple(
        measure_segment(time[rows], window.trace[rows])
        for rows in np.array_split(np.flatnonzero(window.valid), SEGMENT_COUNT)
    )
    agreeing = find_agreeing_segments(segments)
    consensus_bpm = None
    reasons = peak_result.reasons
    if len(agreeing) < MIN_AGREEING_SEGMENTS:
        reasons += ("lack_of_ir_period_consensus",)
    else:
        consensus_bpm = float(60 / np.median([segments[i].period_s for i in agreeing]))
        if abs(consensus_bpm - peak_result.spectral_candidate_bpm) > MAX_BPM_DISAGREEMENT:
            reasons += ("segment_period_disagrees_with_spectrum",)

    return replace(peak_result, reasons=reasons), Periodicity(segments, agreeing, consensus_bpm)
