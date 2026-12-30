"""Streaming MAX30102 BPM prototype. Only the replay tool computes offline filters."""

from collections import deque
from dataclasses import asdict
import json
from math import ceil
import sys

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi

from ppg_peak_check import BAND_HZ, EDGE_SECONDS, SAMPLE_HZ
from ppg_quality_check import (
    CONTACT_GUARD_MS,
    CONTACT_LEVEL_TOLERANCE,
    MAX_SAMPLE_GAP_MS,
    MIN_PEAK_INTERVALS,
    MIN_WINDOW_SAMPLES,
    WINDOW_SECONDS,
    PreparedPPGWindow,
    QualityResult,
    evaluate_window,
    negative_two_threshold_peaks,
    stable_contact_samples,
)

STEP_MS = 1000 // SAMPLE_HZ
WINDOW_MS = WINDOW_SECONDS * 1000
WINDOW_SAMPLES = WINDOW_SECONDS * SAMPLE_HZ
UPDATE_MS = 5000
STREAM_TIMEOUT_MS = 500
PRESENCE_MS = 350
BASELINE_SAMPLES = 160
BASELINE_CEILING = 20000
RAIL_THRESHOLD = 259522
ADC_MAX = 262143
BUFFER_MS = WINDOW_MS + CONTACT_GUARD_MS + MAX_SAMPLE_GAP_MS


def min_intervals_for(length_s):
    # Preserve the 30-second baseline's interval density after trimming edges.
    return ceil(MIN_PEAK_INTERVALS * (length_s - 2 * EDGE_SECONDS) / (WINDOW_SECONDS - 2 * EDGE_SECONDS))


class CausalBandpass:
    def __init__(self):
        self.sos = butter(3, BAND_HZ, "bandpass", fs=SAMPLE_HZ, output="sos")
        self.initial = sosfilt_zi(self.sos)
        self.state = None

    def reset(self):
        self.state = None

    def push(self, values):
        values = np.asarray(values, dtype=float)
        if self.state is None:
            self.state = self.initial * values[0]
        filtered, self.state = sosfilt(self.sos, values, zi=self.state)
        return filtered


class RealtimePPG:
    """Receives clocked samples in order and emits timestamped states/estimates."""

    def __init__(self, emit, *, observe_window=None, window_lengths=(WINDOW_SECONDS,), observe_policy=None,
                 observe_filter=None):
        self.emit = emit
        self.observe_filter = observe_filter
        self.observe_window = observe_window
        self.observe_policy = observe_policy
        self.window_lengths = tuple(sorted(window_lengths, reverse=True))
        self.filter = CausalBandpass()
        self.grid = deque(maxlen=BUFFER_MS // STEP_MS + 2)
        self.native = deque()
        self.off_samples = deque(maxlen=BASELINE_SAMPLES)
        self.pending = deque(maxlen=PRESENCE_MS + 1)
        self.baseline = None
        self.on_limit = self.off_limit = None
        self.state = None
        self.current_bpm = self.expires_ms = self.stable_anchor = None
        self.last_arrival = self.last_tick = None
        self.contact_tick = self.release_tick = None
        self.previous_native = self.next_grid = self.next_window = None
        self.next_settling_check = None
        self.first_contact_ms = self.first_baseline_ms = None
        self.last_clock_ms = None
        self.duplicates = 0

    def publish(self, now, state, reason=None, *, quality=None, bounds=None, force=False):
        if not force and self.state == state and self.current_bpm is None:
            return
        self.state = state
        self.current_bpm = quality.bpm if quality is not None else None
        self.expires_ms = now + UPDATE_MS if self.current_bpm is not None else None
        self.emit({
            "time_ms": now, "state": state, "bpm": self.current_bpm, "valid_until_ms": self.expires_ms,
            "reason": reason, "window_start_ms": bounds[0] if bounds is not None else None,
            "window_end_ms": bounds[1] if bounds is not None else None,
            "quality": asdict(quality) if quality is not None else None,
        })

    def reset_contact(self):
        self.filter.reset()
        self.native.clear()
        self.grid.clear()
        self.pending.clear()
        self.contact_tick = self.release_tick = self.stable_anchor = None
        self.previous_native = self.next_grid = self.next_window = None
        self.next_settling_check = None

    def fault(self, now, reason, *, forget_baseline=False):
        self.reset_contact()
        self.off_samples.clear()
        self.last_tick = self.last_arrival = None
        if forget_baseline:
            self.baseline = self.on_limit = self.off_limit = None
        self.publish(now, "SIGNAL_INVALID", reason, force=self.state != "SIGNAL_INVALID")

    def advance(self, now):
        if self.last_clock_ms is not None and now < self.last_clock_ms:
            raise ValueError("arrival times must be nondecreasing")
        self.last_clock_ms = now
        if self.last_arrival is not None and now - self.last_arrival >= STREAM_TIMEOUT_MS:
            self.fault(self.last_arrival + STREAM_TIMEOUT_MS, "stream_timeout")
        elif self.expires_ms is not None and now >= self.expires_ms:
            self.publish(self.expires_ms, "ACQUIRING", "estimate_expired")

    def finish(self, now):
        self.advance(now)
        self.publish(now, "SIGNAL_INVALID", "stream_ended", force=True)

    def add_baseline(self, point, now):
        _, red, ir = point
        if max(red, ir) >= BASELINE_CEILING:
            self.off_samples.clear()
            self.publish(now, "AWAIT_BASELINE", "off_finger_level_too_high")
            return
        self.off_samples.append((red, ir))
        self.publish(now, "AWAIT_BASELINE")
        if len(self.off_samples) < BASELINE_SAMPLES:
            return
        levels = np.array(self.off_samples)
        dc = np.sort(levels, axis=0)[BASELINE_SAMPLES // 2]
        if np.any(np.ptp(levels, axis=0) > np.maximum(600, 0.1 * dc)):
            self.off_samples.clear()
            return
        margin = np.maximum(3000, 0.3 * dc)
        self.on_limit = np.ceil(dc + margin)
        if np.any(self.on_limit >= RAIL_THRESHOLD):
            self.off_samples.clear()
            return
        self.baseline, self.off_limit = dc, dc + margin / 2
        if self.first_baseline_ms is None:
            self.first_baseline_ms = now
        self.publish(now, "NO_CONTACT")

    def feed(self, now, tick, red, ir):
        self.advance(now)
        if self.last_tick is not None:
            gap = tick - self.last_tick
            if gap < 0 or gap > MAX_SAMPLE_GAP_MS:
                self.fault(now, "ppg_timestamp_discontinuity", forget_baseline=gap < 0)
            elif gap == 0:
                self.duplicates += 1
                return
        if min(red, ir) < 0 or max(red, ir) > ADC_MAX:
            self.fault(now, "adc_out_of_range")
            return
        self.last_arrival, self.last_tick = now, tick
        point = (tick, red, ir)
        if self.baseline is None:
            self.add_baseline(point, now)
            return
        if self.contact_tick is None:
            if red < self.on_limit[0] or ir < self.on_limit[1]:
                self.pending.clear()
                self.publish(now, "NO_CONTACT")
                return
            self.pending.append(point)
            if tick - self.pending[0][0] < PRESENCE_MS:
                return
            self.contact_tick = self.pending[0][0]
            if self.first_contact_ms is None:
                self.first_contact_ms = now
            self.next_window = self.contact_tick + 1000 * min(self.window_lengths) + CONTACT_GUARD_MS
            self.next_settling_check = self.contact_tick + 3000
            self.publish(now, "CONTACT_DETECTED")
            for observed in self.pending:
                self.append(observed)
            self.pending.clear()
            return

        if red < self.off_limit[0] and ir < self.off_limit[1]:
            if self.release_tick is None:
                self.release_tick = tick
                self.next_settling_check = tick + 3000
                self.publish(now, "CONTACT_LOST", "optical_level_low")
            if tick - self.release_tick >= PRESENCE_MS:
                self.reset_contact()
                self.publish(now, "NO_CONTACT", "release_confirmed")
                return
            self.append(point)
            return
        self.release_tick = None
        self.append(point)

        if max(red, ir) >= RAIL_THRESHOLD:
            self.stable_anchor = None
            self.publish(now, "SIGNAL_INVALID", "adc_near_rail")
        elif self.stable_anchor is not None and np.any(
            np.abs(np.array((red, ir)) - self.stable_anchor) > CONTACT_LEVEL_TOLERANCE * self.stable_anchor
        ):
            self.stable_anchor = None
            self.publish(now, "SIGNAL_INVALID", "optical_level_changed")
        elif self.state in {"CONTACT_DETECTED", "CONTACT_SETTLING", "CONTACT_LOST"}:
            phase = "CONTACT_SETTLING"
            if tick >= self.next_settling_check:
                self.next_settling_check = tick + 1000
                if self.dc_has_settled(tick):
                    phase = "ACQUIRING"
            self.publish(now, phase)
        if tick >= self.next_window:
            self.next_window = tick + UPDATE_MS
            self.score(now)

    def dc_has_settled(self, tick):
        blocks = [[point[1:] for point in self.native if start <= point[0] < start + 1000]
                  for start in range(tick - 3000, tick, 1000)]
        if not all(blocks):
            return False
        dc = np.array([np.median(block, axis=0) for block in blocks])
        # This reports optical settling. The original 30-second quality gate
        # still decides whether to publish bpm.
        return bool(np.all(np.abs(np.diff(dc, axis=0)) <= 0.02 * dc[:-1]))

    def append(self, point):
        tick, _, ir = point
        self.native.append(point)
        while self.native[0][0] < tick - BUFFER_MS:
            self.native.popleft()
        if self.previous_native is None:
            self.next_grid = ((tick + STEP_MS - 1) // STEP_MS) * STEP_MS
            self.previous_native = point
        prev, _, previous_ir = self.previous_native
        times = np.arange(self.next_grid, tick + 1, STEP_MS, dtype=np.int64)
        if len(times):
            # Emit interpolated points only after both bracketing samples have arrived.
            values = np.interp(times, [prev, tick], [previous_ir, ir]) if prev != tick else [ir]
            filtered = self.filter.push(values)
            self.grid.extend(zip(times, values, filtered, strict=True))
            if self.observe_filter is not None:
                for timestamp, value in zip(times, filtered, strict=True):
                    self.observe_filter(int(timestamp), float(value))
            self.next_grid = int(times[-1]) + STEP_MS
        self.previous_native = point

    def prepare_scoring_window(self, end, length):
        start = end - 1000 * length
        grid = np.array([row for row in self.grid if start <= row[0] < end])
        points = np.array([point[1:] for point in self.native if start <= point[0] < end])
        trailing = np.array([point[1:] for point in self.native if point[0] >= end])
        window = QualityResult(reasons=("insufficient_ppg_samples",), window_start_ms=start, window_end_ms=end)
        anchor = None
        if len(grid) == length * SAMPLE_HZ and len(points) >= ceil(MIN_WINDOW_SAMPLES * length / WINDOW_SECONDS):
            stable = stable_contact_samples(points, np.ones(len(points), dtype=bool))
            if stable is None or not np.all(stable):
                window = QualityResult(reasons=("unstable_raw_contact_in_window",), window_start_ms=start, window_end_ms=end)
            elif np.any(points >= RAIL_THRESHOLD):
                window = QualityResult(reasons=("adc_near_rail",), window_start_ms=start, window_end_ms=end)
            elif np.ptp(points[:, 1]) == 0:
                window = QualityResult(reasons=("flat_ir_signal",), window_start_ms=start, window_end_ms=end)
            else:
                anchor = np.median(points, axis=0)
                if len(trailing) and (np.any(trailing >= RAIL_THRESHOLD) or
                                      np.any(np.abs(trailing - anchor) > CONTACT_LEVEL_TOLERANCE * anchor)):
                    window = QualityResult(reasons=("current_contact_unstable",), window_start_ms=start, window_end_ms=end)
                    anchor = None
                else:
                    time = grid[:, 0] / 1000
                    valid = (time >= time[0] + EDGE_SECONDS) & (time < time[-1] - EDGE_SECONDS)
                    timing = QualityResult(window_start_ms=start, window_end_ms=end)
                    window = PreparedPPGWindow(time, grid[:, 2], valid, timing)
        return window, grid[:, 1] if grid.ndim == 2 else np.empty(0), anchor

    def score(self, now):
        if not self.grid:
            return
        end = int(self.grid[-1][0]) - CONTACT_GUARD_MS + STEP_MS
        candidates = {}
        for length in self.window_lengths:
            window, grid_ir, anchor = self.prepare_scoring_window(end, length)
            result = evaluate_window(window, negative_two_threshold_peaks, min_intervals=min_intervals_for(length))
            candidates[length] = (window, grid_ir, anchor, result)
        # Longest passing window. If every length fails, report the shortest
        # available attempt and retain all other rejection reasons for audit.
        selected = next((length for length, row in candidates.items() if row[3].bpm is not None),
                        min(self.window_lengths))
        window, grid_ir, self.stable_anchor, result = candidates[selected]
        bounds = (end - 1000 * selected, end)
        self.publish(now, "EVALUATING", force=True, bounds=bounds)
        self.publish(now, "BPM_AVAILABLE" if result.bpm is not None else "SIGNAL_INVALID",
                     result.reasons[0] if result.reasons else None, quality=result, bounds=bounds, force=True)
        if self.observe_window is not None:
            self.observe_window(now, window, grid_ir, result)
        if self.observe_policy is not None:
            self.observe_policy(now, end, selected, {length: row[3] for length, row in candidates.items()})


def raw_sample(line):
    fields = line.split(",")
    if len(fields) == 17 and fields[0] == "RAW" and fields[3:5] == ["1", "1"]:
        try:
            return tuple(int(fields[index]) for index in (2, 5, 6, 7))
        except ValueError:
            return None
    return None


def stream():
    """Read host_monotonic_ms|serial_line from the PowerShell serial bridge."""
    engine = RealtimePPG(lambda event: print(json.dumps(event, allow_nan=False), flush=True))
    now = 0
    try:
        for row in sys.stdin:
            stamp, line = row.rstrip("\r\n").split("|", 1)
            now = int(stamp)
            sample = raw_sample(line)
            if sample:
                _, tick, red, ir = sample
                engine.feed(now, tick, red, ir)
            else:
                engine.advance(now)
                if line.startswith("ERROR,") or (line.startswith("STATE,") and line.split(",")[2] != "1"):
                    engine.fault(now, "sensor_io_error")
    finally:
        engine.finish(now)


if __name__ == "__main__":
    stream()
