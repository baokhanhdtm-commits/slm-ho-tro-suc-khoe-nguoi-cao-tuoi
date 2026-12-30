"""Independent SpO2 telemetry derived from the existing synchronized RAW stream."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import logging

import numpy as np
from scipy.signal import butter, find_peaks, sosfiltfilt

from mqtt_telemetry.spo2_contract import Spo2Event

WINDOW_MS = 20_000
STEP_MS = 5_000
TTL_MS = 6_000
MAX_GAP_MS = 20
ADC_MAX = (1 << 18) - 1
BAND = butter(3, (0.6, 5.0), btype='bandpass', fs=100, output='sos')
D3_REGS = frozenset(('PART_ID=0x15', 'FIFO_CONFIG=0x00', 'MODE_CONFIG=0x03',
                     'SPO2_CONFIG=0x27', 'LED1_PA=0x30', 'LED2_PA=0x30'))
LOG = logging.getLogger(__name__)


def robust_sigma(x, axis=0):
    return 1.4826 * np.median(np.abs(x - np.median(x, axis=axis)), axis=axis)


def estimate(samples):
    """Score a closed 20 s window. Return a rounded prototype value and a quality reason."""
    raw = np.asarray(samples, dtype=float)
    if raw.ndim != 2 or raw.shape[1] != 3 or len(raw) < 1960:
        return None, 'missing_pairs'
    ticks, levels = raw[:, 0], raw[:, 1:]
    increments = np.diff(ticks)
    if np.any(increments <= 0) or np.any(increments > MAX_GAP_MS) or ticks[-1] - ticks[0] < WINDOW_MS - 20:
        return None, 'timestamp_gap'
    if np.any((levels <= 0) | (levels >= ADC_MAX)):
        return None, 'adc_clipping'
    dc = np.median(levels, axis=0)
    if np.any(dc <= 0) or np.any(levels < dc * .5):
        return None, 'unstable_contact'
    drift = np.abs(np.median(levels[-200:], axis=0) - np.median(levels[:200], axis=0)) / dc
    if np.any(drift > .03):
        return None, 'dc_drift'
    grid = np.arange(ticks[0], ticks[-1] + 1, 10)
    regular = np.column_stack([np.interp(grid, ticks, channel) for channel in levels.T])
    trace = sosfiltfilt(BAND, regular, axis=0)
    inner = trace[100:-100]
    if (np.any(inner.std(axis=0) <= 0) or np.corrcoef(inner.T)[0, 1] < .70):
        return None, 'red_ir_disagree'
    ir = inner[:, 1]
    peaks, _ = find_peaks(-ir, distance=50, prominence=max(1.0, float(.6 * robust_sigma(ir))))
    peaks += 100
    intervals = np.diff(peaks)
    typical = np.median(intervals) if len(intervals) else 0
    ratios = []
    for a, b in zip(peaks[:-1], peaks[1:]):
        if not 50 <= b-a <= 170 or abs(b-a-typical) > .25*typical:
            continue
        start, end = np.searchsorted(ticks, (grid[a], grid[b]))
        native = levels[start:end]
        if len(native) < 2:
            continue
        ac = np.diff(np.percentile(trace[a:b], (5, 95), axis=0), axis=0)[0]
        noise = np.maximum(1, robust_sigma(np.diff(native, axis=0)) / np.sqrt(2))
        if np.any(ac <= 3 * noise):
            continue
        red, ir = ac / np.median(native, axis=0)
        ratios.append(red / ir)
    if len(ratios) < 8:
        return None, 'few_clean_beats'
    ratio = float(np.median(ratios))
    if np.median(np.abs(np.asarray(ratios) - ratio)) > .20 * ratio:
        return None, 'unstable_ratio'
    # Approximate reference relation published with the Maxim/SparkFun example.
    # This optical assembly and the estimator above have no paired calibration.
    if not .35 <= ratio <= 1.25:
        return None, 'ratio_outside_demo_range'
    spo2 = -45.060 * ratio**2 + 30.354 * ratio + 94.845
    return round(spo2, 1), None


class Spo2Bridge:
    """Own the oxygen sample buffer without adding work to the firmware BPM scheduler."""

    def __init__(self, decoder, publish, *, evaluator=estimate):
        self.decoder, self.publish, self.evaluator = decoder, publish, evaluator
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='spo2')
        self.samples = deque(maxlen=2300)
        self.identity = None
        self.seq = 0
        self.verified = False
        self.last_raw_at = None
        self.next_window = None
        self.generation = 0
        self.future = None
        self.current = None
        self.next_heartbeat = 0

    def _emit(self, state, reason=None, value=None, measured=None):
        # Use the HR decoder's device, stream and contact identifiers.
        device, stream, contact = self.identity
        self.seq += 1
        self.current = Spo2Event(device, stream, contact, self.seq, value, value is not None, state, reason,
                                 measured, measured + TTL_MS if measured is not None else None,
                                 WINDOW_MS if measured is not None else None)
        self.publish(self.current)

    def _reset_window(self):
        self.samples.clear()
        self.generation += 1
        self.next_window = None

    def _sync(self):
        d = self.decoder
        identity = (d.device_id, d.stream_id, d.contact_id)
        if not d.stream_id:
            return
        if self.identity != identity:
            if self.identity is None or self.identity[1] != identity[1]:
                self.seq = 0
            self.identity = identity
            self._reset_window()
            self.last_raw_at = None
            self._emit('CONTACT_SETTLING' if d.in_contact else 'NO_CONTACT')

    def _clear_active(self, state, reason):
        self._reset_window()
        if self.current and (self.current.state != state or self.current.reason != reason):
            self._emit(state, reason)

    def feed(self, line, now_ms):
        fields = line.split(',')
        if fields[0] in ('BOOT', 'PPG_LED_CHANGE'):
            self.verified = False
        elif fields[0] == 'PPG_REGS':
            self.verified = D3_REGS.issubset(fields[1:])
        self._sync()
        if not self.identity:
            return
        if not self.decoder.in_contact:
            disconnected = self.decoder.current and self.decoder.current.state == 'DISCONNECTED'
            state = 'DISCONNECTED' if disconnected else 'NO_CONTACT'
            self._clear_active(state, self.decoder.current.reason if disconnected else None)
            return
        if not self.verified:
            self._clear_active('LOW_QUALITY', 'sensor_config_unverified')
            return
        if fields[0] == 'PPG_DIAG' and len(fields) > 9 and fields[9] not in ('0', ''):
            self._clear_active('LOW_QUALITY', 'fifo_overflow')
        if fields[0] != 'RAW' or len(fields) != 17 or fields[3:5] != ['1', '1']:
            return
        try:
            tick, red, ir = map(int, fields[5:8])
        except ValueError:
            return
        offset = self.decoder.clock_offset
        if offset is None or now_ms - (offset + tick) not in range(-250, 501):
            return
        self.last_raw_at = now_ms
        if not 0 < red < ADC_MAX or not 0 < ir < ADC_MAX:
            self._clear_active('LOW_QUALITY', 'adc_clipping')
            return
        if self.samples:
            previous = self.samples[-1]
            if tick == previous[0]:
                return
            if not 0 < tick - previous[0] <= MAX_GAP_MS:
                self._clear_active('LOW_QUALITY', 'timestamp_gap')
            elif any(min(a, b) * 2 < max(a, b) for a, b in zip((red, ir), previous[1:])):
                self._clear_active('LOW_QUALITY', 'unstable_contact')
                return
        self.samples.append((tick, red, ir))
        while self.samples[0][0] < tick - WINDOW_MS:
            self.samples.popleft()
        if self.next_window is None:
            self.next_window = tick + WINDOW_MS - 10
        if len(self.samples) == 1 and self.current.state == 'CONTACT_SETTLING':
            self._emit('ACQUIRING')
        if tick >= self.next_window and self.future is None:
            token, measured = self.generation, offset + tick
            self.future = (token, measured, self.executor.submit(self.evaluator, tuple(self.samples)))
            self.next_window = tick + STEP_MS

    def poll(self, now_ms):
        self._sync()
        if not self.current:
            return
        if not self.decoder.in_contact:
            disconnected = self.decoder.current and self.decoder.current.state == 'DISCONNECTED'
            self._clear_active('DISCONNECTED' if disconnected else 'NO_CONTACT',
                               self.decoder.current.reason if disconnected else None)
        elif self.last_raw_at is not None and now_ms - self.last_raw_at > 500:
            self._clear_active('LOW_QUALITY', 'raw_stream_timeout')
            self.last_raw_at = None
        if self.future and self.future[2].done():
            token, measured, future = self.future
            self.future = None
            try:
                value, reason = future.result()
            except Exception:
                LOG.exception('SpO2 window evaluation failed')
                value, reason = None, 'estimator_error'
            if token == self.generation and now_ms < measured + TTL_MS:
                self._emit('SPO2_AVAILABLE' if value is not None else 'LOW_QUALITY', reason, value, measured if value is not None else None)
        if self.current.valid and now_ms >= self.current.valid_until:
            self._emit('UPDATING', 'estimate_expired')
        if not self.current.valid and now_ms >= self.next_heartbeat:
            self.seq += 1
            self.current = replace(self.current, seq=self.seq)
            self.publish(self.current)
            self.next_heartbeat = now_ms + 1000

    def disconnect(self, reason):
        self.verified = False
        self._sync()
        if self.current:
            self._clear_active('DISCONNECTED', reason)
            return self.current
        return None

    def close(self):
        self.executor.shutdown(wait=True, cancel_futures=True)
