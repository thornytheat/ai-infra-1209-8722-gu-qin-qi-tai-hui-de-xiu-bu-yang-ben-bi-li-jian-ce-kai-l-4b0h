from __future__ import annotations

import unittest

from guqin_lacquer_ab.peel_fault_breaker import (
    BreakerState,
    GuardrailCheckInput,
    ObservationWindow,
    PeelFaultBreakerService,
    WindowContractError,
)


def _policy_snapshot(
    start_utc: str = "2026-06-01T00:00:00Z",
    end_utc: str = "2026-07-01T00:00:00Z",
    breaker_tripped: bool = False,
) -> dict:
    return {
        "baseline_craft_id": "TRAD_DEER_ANTLER_BASELINE",
        "breaker_tripped": breaker_tripped,
        "guardrail_policy": {
            "window_start_utc": start_utc,
            "window_end_utc": end_utc,
            "max_crack_rate": 0.045,
            "max_peel_rate": 0.030,
            "srm_alpha": 0.001,
            "min_observations": 20,
        },
    }


class TestPeelFaultBreaker(unittest.TestCase):
    def test_utc_half_open_window_includes_start_and_excludes_end(self) -> None:
        win = ObservationWindow.from_iso("2026-06-01T00:00:00Z", "2026-07-01T00:00:00Z")
        self.assertTrue(win.contains("2026-06-01T00:00:00Z"))
        self.assertTrue(win.contains("2026-06-01T08:00:00+08:00"))
        self.assertFalse(win.contains("2026-07-01T00:00:00Z"))
        self.assertFalse(win.contains("2026-05-31T23:59:59Z"))

    def test_rejects_naive_timestamps_and_inverted_window(self) -> None:
        with self.assertRaises(WindowContractError) as ctx_naive:
            ObservationWindow.from_iso("2026-06-01T00:00:00", "2026-07-01T00:00:00Z")
        self.assertEqual(ctx_naive.exception.code, "NAIVE_DATETIME_FORBIDDEN")

        with self.assertRaises(WindowContractError) as ctx_inv:
            ObservationWindow.from_iso("2026-07-01T00:00:00Z", "2026-06-01T00:00:00Z")
        self.assertEqual(ctx_inv.exception.code, "DEGENERATE_WINDOW")

    def test_trips_to_traditional_baseline_on_crack_or_peel_breach(self) -> None:
        breaker = PeelFaultBreakerService(_policy_snapshot(), config_hash="cfg_1", version=1)
        receipt = breaker.evaluate_guardrail(
            GuardrailCheckInput(
                experiment_id="exp_antler_graded",
                timestamp_utc="2026-06-15T12:00:00Z",
                total_zithers=120,
                mean_crack_rate=0.068,
                mean_peel_rate=0.039,
                srm_detected=True,
                srm_p_value=1e-6,
            )
        )
        self.assertTrue(receipt.tripped)
        self.assertEqual(receipt.state, BreakerState.TRIPPED)
        self.assertEqual(receipt.active_craft_id, "TRAD_DEER_ANTLER_BASELINE")
        self.assertEqual(len(receipt.breach_reasons), 3)

        halted, craft = breaker.is_experiment_halted("exp_antler_graded", "2026-06-15T12:30:00Z")
        self.assertTrue(halted)
        self.assertEqual(craft, "TRAD_DEER_ANTLER_BASELINE")

    def test_holds_closed_when_observations_below_minimum_sample_threshold(self) -> None:
        breaker = PeelFaultBreakerService(_policy_snapshot(), config_hash="cfg_1", version=1)
        receipt = breaker.evaluate_guardrail(
            GuardrailCheckInput(
                experiment_id="exp_small_n",
                timestamp_utc="2026-06-15T12:00:00Z",
                total_zithers=10,
                mean_crack_rate=0.10,
                mean_peel_rate=0.10,
            )
        )
        self.assertFalse(receipt.tripped)
        self.assertEqual(receipt.state, BreakerState.CLOSED)

    def test_outside_half_open_window_returns_outside_window_state(self) -> None:
        breaker = PeelFaultBreakerService(_policy_snapshot(), config_hash="cfg_1", version=1)
        receipt = breaker.evaluate_guardrail(
            GuardrailCheckInput(
                experiment_id="exp_antler_graded",
                timestamp_utc="2026-07-01T00:00:00Z",
                total_zithers=200,
                mean_crack_rate=0.01,
                mean_peel_rate=0.01,
            )
        )
        self.assertEqual(receipt.state, BreakerState.OUTSIDE_WINDOW)
        self.assertFalse(receipt.in_observation_window)
        self.assertEqual(receipt.active_craft_id, "TRAD_DEER_ANTLER_BASELINE")

    def test_invalidate_cache_updates_config_hash_and_clears_prior_trips(self) -> None:
        breaker = PeelFaultBreakerService(_policy_snapshot(), config_hash="cfg_1", version=1)
        breaker.evaluate_guardrail(
            GuardrailCheckInput(
                experiment_id="exp_antler_graded",
                timestamp_utc="2026-06-15T12:00:00Z",
                total_zithers=100,
                mean_crack_rate=0.08,
                mean_peel_rate=0.01,
            )
        )
        self.assertTrue(breaker.is_experiment_halted("exp_antler_graded", "2026-06-15T12:05:00Z")[0])

        diag = breaker.invalidate_cache("cfg_2", 2, _policy_snapshot(breaker_tripped=False))
        self.assertEqual(diag["cached_config_hash"], "cfg_2")
        self.assertEqual(diag["invalidation_count"], 1)
        self.assertFalse(breaker.is_experiment_halted("exp_antler_graded", "2026-06-15T12:05:00Z")[0])


if __name__ == "__main__":
    unittest.main()
