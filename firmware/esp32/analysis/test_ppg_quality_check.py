import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ppg_peak_check import LOCKOUT_SECONDS, SAMPLE_HZ
from ppg_quality_check import (
    PreparedPPGWindow, QualityResult, evaluate_window, measure_log,
    negative_two_threshold_peaks, prepare_window, two_threshold_peaks,
)


class PpgQualityTests(unittest.TestCase):
    def setUp(self):
        time = np.arange(3600) / SAMPLE_HZ
        ir = 120000 + np.rint(400 * np.sin(2 * np.pi * 63 / 60 * time)).astype(int)
        self.samples = np.column_stack((np.rint(time * 1000).astype(int), ir, ir))
        self.markers = {"contact_start_ms": "0", "capture_end_ms": "35000"}

    def test_bpm_consistent_with_log_and_explicit_legacy_result(self):
        with patch("ppg_quality_check.read_ppg_log", return_value=(self.samples, self.markers)):
            log = measure_log(Path("fixture.log"))
        prepared = prepare_window(self.samples, self.markers)
        quality = evaluate_window(prepared, two_threshold_peaks)
        self.assertAlmostEqual(quality.bpm, 63, delta=0.6)
        self.assertEqual(quality.bpm, log["bpm"])
        self.assertEqual(quality.bpm, quality.interval_candidate_bpm)
        self.assertEqual(quality.accepted_spectral_bpm, quality.spectral_candidate_bpm)
        self.assertNotEqual(quality.bpm, quality.accepted_spectral_bpm)

    def test_rejected_candidates_cannot_be_reported(self):
        quality = QualityResult(reasons=("ir_peak_intervals_irregular",),
                                interval_candidate_bpm=64.0, spectral_candidate_bpm=62.0)
        self.assertIsNone(quality.bpm)
        self.assertIsNone(quality.accepted_spectral_bpm)

    def test_negative_only_changes_detector_input(self):
        prepared = prepare_window(self.samples, self.markers)
        positive = evaluate_window(prepared, two_threshold_peaks)
        negative = evaluate_window(prepared, negative_two_threshold_peaks)
        lockout = round(LOCKOUT_SECONDS * SAMPLE_HZ)
        np.testing.assert_array_equal(
            negative_two_threshold_peaks(prepared.trace, prepared.valid, lockout),
            two_threshold_peaks(-prepared.trace, prepared.valid, lockout),
        )
        self.assertEqual(positive.spectral_candidate_bpm, negative.spectral_candidate_bpm)
        self.assertAlmostEqual(negative.bpm, 63, delta=0.6)

    def test_detected_finger_can_have_unstable_contact(self):
        self.assertIsInstance(prepare_window(self.samples, self.markers), PreparedPPGWindow)
        self.samples[1200:1400, 1] += 12000
        rejected = prepare_window(self.samples, self.markers)
        self.assertEqual(rejected.reasons, ("unstable_raw_contact_in_window",))
        self.assertIsNone(evaluate_window(rejected, negative_two_threshold_peaks).bpm)


if __name__ == "__main__":
    unittest.main()
