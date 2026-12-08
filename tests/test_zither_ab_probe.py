from __future__ import annotations

import unittest

from guqin_lacquer_ab.zither_ab_probe import (
    ProbeStatusCode,
    ZitherAbProbeService,
)


class TestZitherAbProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = ZitherAbProbeService()

    def test_handles_empty_relevant_set_without_zero_division(self) -> None:
        rep = self.probe.evaluate_slice(
            {
                "slice_id": "empty_rel",
                "relevant_artisans": [],
                "predicted_artisans": ["ART_SHEN_ANTLER", "ART_ZHOU_THIN_BUFF"],
                "uplift_scores": {"ART_SHEN_ANTLER": 0.03},
            }
        )
        self.assertEqual(rep.status_code, ProbeStatusCode.EMPTY_RELEVANT_SET)
        self.assertIsNone(rep.recall_at_k)
        self.assertIsNone(rep.ndcg_at_k)
        self.assertTrue(rep.warnings)

    def test_handles_empty_predictions_without_zero_division(self) -> None:
        rep = self.probe.evaluate_slice(
            {
                "slice_id": "empty_pred",
                "relevant_artisans": ["ART_SHEN_ANTLER"],
                "predicted_artisans": [],
            }
        )
        self.assertEqual(rep.status_code, ProbeStatusCode.EMPTY_PREDICTIONS)
        self.assertIsNone(rep.recall_at_k)
        self.assertIsNone(rep.ndcg_at_k)
        self.assertIsNone(rep.mean_uplift)

    def test_flags_all_negative_bucket_explicitly(self) -> None:
        rep = self.probe.evaluate_slice(
            {
                "slice_id": "all_neg",
                "relevant_artisans": ["ART_GU_FIR_URUSHI"],
                "predicted_artisans": ["ART_LU_CERAMIC_SEAL", "ART_ZHOU_THIN_BUFF"],
                "outcome_labels": {"ART_LU_CERAMIC_SEAL": 0, "ART_ZHOU_THIN_BUFF": 0},
                "uplift_scores": {"ART_LU_CERAMIC_SEAL": -0.05, "ART_ZHOU_THIN_BUFF": -0.01},
            }
        )
        self.assertEqual(rep.status_code, ProbeStatusCode.ALL_NEGATIVE_BUCKET)
        self.assertEqual(rep.recall_at_k, 0.0)
        self.assertEqual(rep.ndcg_at_k, 0.0)
        self.assertLess(rep.mean_uplift, 0.0)

    def test_computes_exact_recall_and_ndcg_for_healthy_slice(self) -> None:
        rep = self.probe.evaluate_slice(
            {
                "slice_id": "healthy_paulownia",
                "relevant_artisans": ["ART_SHEN_ANTLER", "ART_ZHOU_THIN_BUFF"],
                "predicted_artisans": [
                    "ART_SHEN_ANTLER",
                    "ART_ZHOU_THIN_BUFF",
                    "TRAD_DEER_ANTLER_BASELINE",
                ],
                "outcome_labels": {"ART_SHEN_ANTLER": 1, "ART_ZHOU_THIN_BUFF": 1},
                "uplift_scores": {"ART_SHEN_ANTLER": 0.08, "ART_ZHOU_THIN_BUFF": 0.04},
                "crack_rate": 0.012,
                "max_crack_rate": 0.045,
            },
            k=3,
        )
        self.assertEqual(rep.status_code, ProbeStatusCode.OK)
        self.assertAlmostEqual(rep.recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(rep.ndcg_at_k, 1.0, places=6)
        self.assertTrue(rep.guardrail_pass)

    def test_marks_guardrail_fail_when_crack_rate_exceeds_threshold(self) -> None:
        rep = self.probe.evaluate_slice(
            {
                "slice_id": "crack_fail_slice",
                "relevant_artisans": ["ART_SHEN_ANTLER"],
                "predicted_artisans": ["ART_SHEN_ANTLER"],
                "outcome_labels": {"ART_SHEN_ANTLER": 1},
                "uplift_scores": {"ART_SHEN_ANTLER": 0.06},
                "crack_rate": 0.072,
                "max_crack_rate": 0.045,
            }
        )
        self.assertEqual(rep.status_code, ProbeStatusCode.OK)
        self.assertFalse(rep.guardrail_pass)
        self.assertTrue(any("Crack rate" in w for w in rep.warnings))

    def test_aggregate_suite_summarizes_ok_and_degenerate_slices(self) -> None:
        agg = self.probe.evaluate_suite(
            [
                {
                    "slice_id": "s1",
                    "relevant_artisans": ["ART_SHEN_ANTLER"],
                    "predicted_artisans": ["ART_SHEN_ANTLER"],
                    "outcome_labels": {"ART_SHEN_ANTLER": 1},
                    "uplift_scores": {"ART_SHEN_ANTLER": 0.05},
                    "crack_rate": 0.01,
                },
                {
                    "slice_id": "s2",
                    "relevant_artisans": [],
                    "predicted_artisans": ["ART_SHEN_ANTLER"],
                },
                {
                    "slice_id": "s3",
                    "relevant_artisans": ["ART_GU_FIR_URUSHI"],
                    "predicted_artisans": [],
                },
            ],
            k=3,
        )
        self.assertEqual(agg.total_slices, 3)
        self.assertEqual(agg.ok_slices, 1)
        self.assertEqual(agg.degenerate_slices, 2)
        self.assertAlmostEqual(agg.mean_recall_at_k, 1.0, places=6)
        self.assertAlmostEqual(agg.guardrail_pass_rate, 1.0, places=6)


if __name__ == "__main__":
    unittest.main()
