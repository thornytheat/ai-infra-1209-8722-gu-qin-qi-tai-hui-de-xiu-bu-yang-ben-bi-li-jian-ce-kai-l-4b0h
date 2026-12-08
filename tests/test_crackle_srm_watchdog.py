from __future__ import annotations

import math
import statistics
import unittest

from guqin_lacquer_ab.crackle_srm_watchdog import (
    CrackleSrmWatchdogService,
    TelemetryInputError,
    WelfordTracker,
    chi2_upper_tail_p,
)


class TestCrackleSrmWatchdog(unittest.TestCase):
    def setUp(self) -> None:
        self.watchdog = CrackleSrmWatchdogService()

    def test_welford_single_pass_avoids_catastrophic_cancellation(self) -> None:
        base = 1_000_000_000.0
        values = [base + 1.0, base + 2.0, base + 3.0, base + 4.0, base + 5.0]
        tracker = WelfordTracker("large_offset_metric")
        tracker.update_many(values)
        snap = tracker.snapshot()
        self.assertEqual(snap.count, 5)
        self.assertAlmostEqual(snap.mean, base + 3.0, places=5)
        self.assertAlmostEqual(snap.variance, 2.5, places=9)
        self.assertAlmostEqual(snap.std_dev, math.sqrt(2.5), places=9)
        self.assertEqual(snap.status_flag, "OK")

    def test_welford_guards_insufficient_samples_and_zero_variance(self) -> None:
        single = WelfordTracker("crack_rate")
        single.update(0.02)
        snap_one = single.snapshot()
        self.assertEqual(snap_one.status_flag, "INSUFFICIENT_SAMPLES")
        self.assertEqual(snap_one.variance, 0.0)
        alert_one = single.evaluate_z_score(0.05)
        self.assertEqual(alert_one.z_score, 0.0)
        self.assertFalse(alert_one.drifted)

        flat = WelfordTracker("peel_rate")
        flat.update_many([0.015, 0.015, 0.015, 0.015])
        snap_flat = flat.snapshot()
        self.assertEqual(snap_flat.status_flag, "ZERO_VARIANCE")
        alert_flat = flat.evaluate_z_score(0.030)
        self.assertEqual(alert_flat.z_score, 0.0)
        self.assertEqual(alert_flat.status_flag, "ZERO_VARIANCE")

    def test_welford_parallel_merge_matches_full_sample_variance(self) -> None:
        left_vals = [0.011, 0.014, 0.018, 0.012]
        right_vals = [0.022, 0.019, 0.015, 0.025, 0.013]
        t1 = WelfordTracker("crack_rate")
        t2 = WelfordTracker("crack_rate")
        t1.update_many(left_vals)
        t2.update_many(right_vals)
        t1.merge(t2)
        snap = t1.snapshot()
        combined = left_vals + right_vals
        self.assertEqual(snap.count, len(combined))
        self.assertAlmostEqual(snap.mean, statistics.mean(combined), places=10)
        self.assertAlmostEqual(snap.variance, statistics.variance(combined), places=10)

    def test_pearson_chi2_srm_passes_balanced_and_flags_skewed_traffic(self) -> None:
        balanced = self.watchdog.evaluate_srm(
            experiment_id="exp_antler",
            observed_counts={"control": 505, "treatment": 495},
            target_ratios={"control": 0.5, "treatment": 0.5},
            alpha=0.001,
        )
        self.assertFalse(balanced.srm_detected)
        self.assertGreater(balanced.p_value, 0.5)

        skewed = self.watchdog.evaluate_srm(
            experiment_id="exp_antler",
            observed_counts={"control": 650, "treatment": 350},
            target_ratios={"control": 0.5, "treatment": 0.5},
            alpha=0.001,
        )
        self.assertTrue(skewed.srm_detected)
        self.assertLess(skewed.p_value, 1e-10)
        self.assertAlmostEqual(skewed.chi2_stat, 90.0, places=6)

    def test_chi2_upper_tail_p_known_critical_values(self) -> None:
        # df=1, chi2=3.841459 -> p ≈ 0.05
        p_df1 = chi2_upper_tail_p(3.841459, 1)
        self.assertAlmostEqual(p_df1, 0.05, places=4)
        # df=2, chi2=9.21034 -> p ≈ 0.01
        p_df2 = chi2_upper_tail_p(9.21034, 2)
        self.assertAlmostEqual(p_df2, 0.01, places=4)

    def test_rejects_invalid_srm_and_non_finite_telemetry(self) -> None:
        with self.assertRaises(TelemetryInputError) as ctx_empty:
            self.watchdog.evaluate_srm("exp_x", {"a": 0, "b": 0}, {"a": 0.5, "b": 0.5})
        self.assertEqual(ctx_empty.exception.code, "EMPTY_SRM_OBSERVATIONS")

        t = WelfordTracker("crack_rate")
        with self.assertRaises(TelemetryInputError) as ctx_nan:
            t.update(float("nan"))
        self.assertEqual(ctx_nan.exception.code, "NON_FINITE_OBSERVATION")


if __name__ == "__main__":
    unittest.main()
