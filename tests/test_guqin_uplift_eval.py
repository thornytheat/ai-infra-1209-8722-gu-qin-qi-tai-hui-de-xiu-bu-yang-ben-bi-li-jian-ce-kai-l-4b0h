from __future__ import annotations

import math
import unittest

from guqin_lacquer_ab.guqin_uplift_eval import (
    GuqinUpliftEvalService,
    UpliftEvaluationError,
    shifted_logsumexp,
    shifted_softmax,
)


class TestGuqinUpliftEval(unittest.TestCase):
    def setUp(self) -> None:
        self.service = GuqinUpliftEvalService(
            {
                "baseline_artisan": {
                    "artisan_id": "TRAD_DEER_ANTLER_BASELINE",
                    "display_name": "Baseline",
                    "wood_specialty": ["paulownia", "fir"],
                    "ash_specialty": ["deer_antler", "ceramic"],
                    "target_rh_pct": 72.0,
                    "recommended_coats": 4,
                    "historical_crack_rate": 0.012,
                },
                "ood_thresholds": {
                    "temperature": 1.0,
                    "max_free_energy": -2.0,
                    "min_humidity_rh": 35.0,
                    "max_humidity_rh": 90.0,
                    "min_coats": 1,
                    "max_coats": 16,
                },
            }
        )

    def test_shifted_logsumexp_and_softmax_handle_extreme_plus_500_logits(self) -> None:
        logits = [500.0, 499.0, -500.0]
        lse = shifted_logsumexp(logits)
        probs = shifted_softmax(logits)
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(lse, 500.0 + math.log(1.0 + math.exp(-1.0)), places=9)
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[0], probs[1])
        self.assertEqual(probs[2], 0.0)

    def test_shifted_softmax_handles_all_negative_minus_500_logits(self) -> None:
        logits = [-500.0, -501.0, -502.0]
        lse = shifted_logsumexp(logits)
        probs = shifted_softmax(logits)
        self.assertTrue(math.isfinite(lse))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)
        self.assertGreater(probs[0], probs[1])
        self.assertGreater(probs[1], probs[2])

    def test_helmholtz_free_energy_rejects_flat_low_confidence_ood_logits(self) -> None:
        verdict = self.service.score_candidates(
            candidate_logits={
                "ART_LU_CERAMIC_SEAL": 0.12,
                "ART_ZHOU_THIN_BUFF": 0.05,
                "TRAD_DEER_ANTLER_BASELINE": -0.10,
            },
            curing_humidity_rh=72.0,
            urushi_coats=4,
            soundboard_wood="paulownia",
            ash_ground="deer_antler",
        )
        self.assertTrue(verdict.ood_rejected)
        self.assertGreater(verdict.free_energy, -2.0)
        self.assertEqual(verdict.recommended_artisan_id, "TRAD_DEER_ANTLER_BASELINE")
        self.assertEqual(verdict.expected_uplift_score, 0.0)

    def test_helmholtz_free_energy_accepts_confident_in_distribution_logits(self) -> None:
        verdict = self.service.score_candidates(
            candidate_logits={
                "ART_SHEN_ANTLER": 5.8,
                "ART_ZHOU_THIN_BUFF": 2.4,
                "TRAD_DEER_ANTLER_BASELINE": 1.1,
            },
            curing_humidity_rh=73.0,
            urushi_coats=5,
            soundboard_wood="paulownia",
            ash_ground="deer_antler",
            experiment_boost=0.03,
        )
        self.assertFalse(verdict.ood_rejected)
        self.assertLess(verdict.free_energy, -2.0)
        self.assertEqual(verdict.recommended_artisan_id, "ART_SHEN_ANTLER")
        self.assertGreater(verdict.expected_uplift_score, 0.03)

    def test_humidity_and_coat_bounds_trigger_ood_fallback(self) -> None:
        verdict = self.service.score_candidates(
            candidate_logits={"ART_SHEN_ANTLER": 6.0, "TRAD_DEER_ANTLER_BASELINE": 1.0},
            curing_humidity_rh=96.5,
            urushi_coats=20,
            soundboard_wood="paulownia",
            ash_ground="deer_antler",
        )
        self.assertTrue(verdict.ood_rejected)
        self.assertEqual(verdict.recommended_artisan_id, "TRAD_DEER_ANTLER_BASELINE")
        self.assertEqual(len(verdict.ood_reasons), 2)

    def test_rejects_empty_and_non_finite_logits(self) -> None:
        with self.assertRaises(UpliftEvaluationError) as ctx_empty:
            shifted_logsumexp([])
        self.assertEqual(ctx_empty.exception.code, "EMPTY_LOGITS")

        with self.assertRaises(UpliftEvaluationError) as ctx_inf:
            shifted_softmax([1.0, float("inf")])
        self.assertEqual(ctx_inf.exception.code, "NON_FINITE_LOGIT")


if __name__ == "__main__":
    unittest.main()
