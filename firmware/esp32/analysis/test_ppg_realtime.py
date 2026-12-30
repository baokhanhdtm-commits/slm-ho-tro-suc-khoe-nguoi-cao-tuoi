import unittest

import numpy as np

from ppg_realtime import CausalBandpass, RealtimePPG, STREAM_TIMEOUT_MS


def synthetic(tick):
    if tick < 2000:
        return 800, 900
    pulse = np.sin(2 * np.pi * 1.10 * (tick - 2000) / 1000)
    return int(120000 + 320 * pulse), int(128000 + 650 * pulse)


def run_until(engine, start, end):
    for tick in range(start, end, 10):
        engine.feed(tick + 2, tick, *synthetic(tick))


class RealtimePPGTests(unittest.TestCase):
    def test_causal_sos_can_resume_between_chunks(self):
        values = np.sin(np.arange(2000) / 15) + 10000
        reference = CausalBandpass().push(values)
        live = CausalBandpass()
        chunks = np.concatenate([live.push(chunk) for chunk in np.array_split(values, 217)])
        np.testing.assert_allclose(chunks, reference, rtol=0, atol=0)

    def test_prefix_is_unchanged_when_future_samples_are_appended(self):
        prefix, extended = [], []
        first, second = RealtimePPG(prefix.append), RealtimePPG(extended.append)
        run_until(first, 0, 39500)
        run_until(second, 0, 39500)
        for tick in range(39500, 51500, 10):
            second.feed(tick + 2, tick, 140000, 150000)
        self.assertEqual(prefix, [item for item in extended if item["time_ms"] < 39500])
        estimates = [item for item in prefix if item["state"] == "BPM_AVAILABLE"]
        self.assertGreaterEqual(len(estimates), 2)
        self.assertAlmostEqual(estimates[0]["bpm"], 66, delta=1)
        self.assertGreaterEqual(estimates[0]["time_ms"], 32100)
        for item in estimates:
            self.assertLessEqual(item["window_end_ms"], item["time_ms"])
            self.assertEqual(item["window_end_ms"] - item["window_start_ms"], 30000)

    def test_release_invalidates_before_hysteresis_confirmation(self):
        events = []
        engine = RealtimePPG(events.append)
        run_until(engine, 0, 37000)
        self.assertIsNotNone(engine.current_bpm)
        engine.feed(37002, 37000, 900, 890)
        self.assertIsNone(engine.current_bpm)
        self.assertEqual(events[-1]["state"], "CONTACT_LOST")
        for tick in range(37010, 37360, 10):
            engine.feed(tick + 2, tick, 900, 890)
        self.assertEqual(events[-1]["state"], "NO_CONTACT")
        self.assertFalse(engine.grid)

    def test_no_stale_estimates_on_timeout_adc_rail_or_level_step(self):
        for ending in ("timeout", "rail", "level_change"):
            with self.subTest(ending=ending):
                events = []
                engine = RealtimePPG(events.append)
                run_until(engine, 0, 37000)
                self.assertIsNotNone(engine.current_bpm)
                if ending == "timeout":
                    engine.advance(36992 + STREAM_TIMEOUT_MS)
                else:
                    engine.next_window = 37000  # test a fault on the update boundary
                    engine.feed(37002, 37000, 260000 if ending == "rail" else 190000, 130000)
                self.assertIsNone(engine.current_bpm)
                self.assertIsNone(events[-1]["valid_until_ms"])
                self.assertEqual(events[-1]["state"], "SIGNAL_INVALID")

    def test_reacquires_after_optical_interference_when_window_is_clean(self):
        events = []
        engine = RealtimePPG(events.append)
        run_until(engine, 0, 40000)
        self.assertIsNotNone(engine.current_bpm)
        for tick in range(40000, 41000, 10):
            engine.feed(tick + 2, tick, 160000, 170000)
        self.assertIsNone(engine.current_bpm)
        run_until(engine, 41000, 76000)
        later = [e for e in events if e["bpm"] is not None and e["time_ms"] >= 40000]
        self.assertTrue(later)
        self.assertGreaterEqual(later[0]["window_start_ms"], 41000)
        self.assertAlmostEqual(later[0]["bpm"], 66, delta=1)

    def test_io_fault_resets_the_segment_even_when_gap_is_short(self):
        events = []
        engine = RealtimePPG(events.append, window_lengths=(30, 20, 15, 10))
        run_until(engine, 0, 37000)
        self.assertIsNotNone(engine.current_bpm)
        engine.fault(37000, 'sensor_io_error')
        self.assertIsNone(engine.current_bpm)
        self.assertFalse(engine.native)
        self.assertFalse(engine.grid)
        run_until(engine, 37010, 52000)
        after_fault = [row for row in events if row['bpm'] is not None and row['time_ms'] > 37000]
        self.assertTrue(after_fault)
        self.assertTrue(all(row['window_start_ms'] >= 37010 for row in after_fault))

    def test_covered_baseline_never_uses_samples_after_release(self):
        events = []
        engine = RealtimePPG(events.append)
        for tick in range(0, 38000, 10):
            engine.feed(tick + 2, tick, 125000, 126000)
        self.assertIsNone(engine.baseline)
        self.assertFalse(any(item["bpm"] is not None for item in events))
        for tick in range(38000, 39700, 10):
            engine.feed(tick + 2, tick, 800, 900)
        self.assertIsNotNone(engine.baseline)
        self.assertEqual(engine.state, "NO_CONTACT")


if __name__ == "__main__":
    unittest.main()
