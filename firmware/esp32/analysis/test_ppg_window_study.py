import unittest

import numpy as np

from ppg_realtime import RealtimePPG, min_intervals_for
from ppg_window_ecg import causal_pleth, score_synthetic_high_rate
from ppg_window_study import audit_timeline
from test_ppg_realtime import run_until


class WindowStudyTest(unittest.TestCase):
    def test_interval_minimum_scales_with_untrimmed_length(self):
        self.assertEqual([min_intervals_for(n) for n in (10, 15, 20, 30)], [4, 6, 8, 12])

    def test_adaptive_starts_short_and_uses_longest_passing_afterwards(self):
        choices = []
        engine = RealtimePPG(lambda event: None, window_lengths=(10, 30, 15, 20),
                             observe_policy=lambda now, end, n, q: choices.append((now, end, n, q)))
        run_until(engine, 0, 43000)
        accepted = [(now, end, n, q) for now, end, n, q in choices if q[n].bpm is not None]
        self.assertEqual(accepted[0][2], 10)
        self.assertEqual(accepted[-1][2], 30)
        self.assertTrue(all(end <= now for now, end, _, _ in choices))
        for _, _, selected, candidates in accepted:
            self.assertEqual(selected, max(n for n, q in candidates.items() if q.bpm is not None))

    def test_native_rate_conversion_is_prefix_invariant(self):
        for native in (125, 500):
            with self.subTest(native=native):
                time = np.arange(40 * native) / native
                samples = np.sin(time * 7)
                cut = 2031
                samples[cut:] += 20
                prefix = causal_pleth(samples[:cut], native)[1]
                extended = causal_pleth(samples, native)[1]
                np.testing.assert_array_equal(prefix, extended[:len(prefix)])

    def test_audit_counts_expiry_separately_and_does_not_double_count_gate_reasons(self):
        def event(time, state, reason=None, *, quality=None, bpm=None, expiry=None):
            return {"time_ms": time, "state": state, "reason": reason,
                    "quality": quality, "bpm": bpm, "valid_until_ms": expiry}

        def reasons(*values):
            return {"reasons": values}

        row = {"trial": "fixture", "scope_start_ms": 0, "scope_end_ms": 10000, "duration_ms": 10000, "valid_ms": 5000}
        timeline = [
            event(0, "AWAIT_BASELINE"),
            event(1000, "ACQUIRING"),
            event(2000, "SIGNAL_INVALID", "ir_peak_intervals_irregular",
                  quality=reasons("ir_peak_intervals_irregular", "spectral_and_interval_bpm_disagree")),
            event(3000, "BPM_AVAILABLE", quality=reasons(), bpm=65, expiry=8000),
            event(8000, "ACQUIRING", "estimate_expired"),
            event(8007, "SIGNAL_INVALID", "spectral_and_interval_bpm_disagree", quality=reasons("spectral_and_interval_bpm_disagree")),
            event(10000, "SIGNAL_INVALID", "stream_ended"),
        ]
        info = audit_timeline(row, timeline)
        self.assertEqual(info["ready_ms"], 2000)
        self.assertEqual(info["post_init_ms"], 8000)
        self.assertEqual(info["cause_ms"]["regularity"], 1000)
        self.assertEqual(info["overlap_ms"]["regularity_and_fft_ms"], 1000)
        self.assertEqual(info["cause_ms"]["expired"], 7)
        self.assertEqual(info["cause_ms"]["fft"], 1993)

    def test_above_lockout_ceiling_cannot_report_true_high_rate(self):
        result = score_synthetic_high_rate()
        fast_pulse = [row for row in result if row["input_bpm"] == 135][0]
        self.assertTrue(all(65 < item["candidate"] < 80 for item in fast_pulse["lengths"].values()))
        self.assertTrue(all(item["bpm"] is None for item in fast_pulse["lengths"].values()))


if __name__ == "__main__":
    unittest.main()
