import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ppg_full_contact_audit import from_experiment, phase_windows


class LedPhaseTests(unittest.TestCase):
    def setUp(self):
        self.metadata = {
            "trial": "F1", "contact_start_ms": "5000", "capture_end_ms": "140040",
            "capture_status": "complete_timed",
            "led_phase_1": "5000,0x24", "led_phase_2": "50020,0x30",
            "led_phase_3": "95040,0x40",
        }

    def test_f_windows_follow_board_acknowledgements(self):
        windows = phase_windows(self.metadata)
        self.assertEqual([led for led, _, _ in windows], ["0x24", "0x30", "0x40"])
        np.testing.assert_allclose([(a, b) for _, a, b in windows],
                                   [(10, 40), (55.02, 85.02), (100.04, 130.04)])

    def test_f_rejects_unknown_order_or_short_phase(self):
        with self.assertRaisesRegex(ValueError, "unexpected LED order"):
            phase_windows(dict(self.metadata, led_phase_2="50020,0x40"))
        with self.assertRaisesRegex(ValueError, "shorter than 45 s"):
            phase_windows(dict(self.metadata, led_phase_3="94700,0x40"))

    def test_f_filters_separately_after_each_transition(self):
        ticks = np.arange(5000, 140040, 10)
        signal = np.zeros(len(ticks), dtype=int)
        for key, baseline in zip(("led_phase_1", "led_phase_2", "led_phase_3"), (110000, 150000, 210000), strict=True):
            start = int(self.metadata[key].split(",")[0])
            selected = (ticks >= start) & (ticks < start + 46000)
            phase_time = (ticks[selected] - start) / 1000
            signal[selected] = baseline + np.rint(100 * np.sin(2 * np.pi * phase_time)).astype(int)
            signal[(ticks >= start) & (ticks < start + 9000)] = 262143
        with patch("ppg_full_contact_audit.read_ppg_log", return_value=(np.column_stack((ticks, signal, signal)), self.metadata)):
            rows = from_experiment(Path("F1_synthetic.log"))["fixed"]
        self.assertEqual([row["ir"]["dc"] for row in rows], [110000, 150000, 210000])
        self.assertEqual([row["ir"]["rail_samples"] for row in rows], [0, 0, 0])


if __name__ == "__main__":
    unittest.main()
