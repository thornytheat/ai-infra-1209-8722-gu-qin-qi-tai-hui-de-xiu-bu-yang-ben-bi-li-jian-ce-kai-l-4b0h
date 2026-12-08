from __future__ import annotations

import unittest

from guqin_lacquer_ab.urushi_ortho_matrix import (
    OrthoAllocationConflictError,
    UrushiOrthoMatrixService,
)


def _sample_snapshot() -> dict:
    return {
        "bucket_modulus": 1000,
        "layers": [
            {"layer_id": "ash_ground_layer", "layer_salt": "salt_ash"},
            {"layer_id": "curing_humidity_layer", "layer_salt": "salt_rh"},
            {"layer_id": "urushi_coat_layer", "layer_salt": "salt_coat"},
        ],
        "experiments": [
            {
                "experiment_id": "exp_high_antler",
                "layer_id": "ash_ground_layer",
                "mutex_domain": "ash_moisture_mutex",
                "priority": 95,
                "bucket_start": 0,
                "bucket_end": 500,
                "allowed_woods": ["paulownia"],
                "allowed_ash": ["deer_antler"],
                "arms": {
                    "control": {"ratio": 0.5, "recipe": "uniform_antler"},
                    "treatment_graded": {"ratio": 0.5, "recipe": "graded_antler"},
                },
            },
            {
                "experiment_id": "exp_low_humidity",
                "layer_id": "curing_humidity_layer",
                "mutex_domain": "ash_moisture_mutex",
                "priority": 60,
                "bucket_start": 0,
                "bucket_end": 500,
                "allowed_woods": ["paulownia", "fir"],
                "allowed_ash": ["deer_antler", "ceramic"],
                "arms": {
                    "control": {"ratio": 0.5, "recipe": "steady_72"},
                    "treatment_ramp": {"ratio": 0.5, "recipe": "ramp_68_78"},
                },
            },
            {
                "experiment_id": "exp_coat_parallel",
                "layer_id": "urushi_coat_layer",
                "mutex_domain": "coat_finish_mutex",
                "priority": 75,
                "bucket_start": 0,
                "bucket_end": 500,
                "allowed_woods": ["paulownia", "fir"],
                "allowed_ash": ["deer_antler", "ceramic"],
                "arms": {
                    "control": {"ratio": 0.5, "recipe": "std_4"},
                    "treatment_thin": {"ratio": 0.5, "recipe": "thin_7"},
                },
            },
        ],
    }


class TestUrushiOrthoMatrix(unittest.TestCase):
    def test_mutex_priority_arbitration_preempts_lower_priority_experiment(self) -> None:
        svc = UrushiOrthoMatrixService(_sample_snapshot(), config_hash="hash_v1", version=1)
        verdict = svc.allocate_slots(
            routing_key="zither_01",
            soundboard_wood="paulownia",
            ash_ground="deer_antler",
            override_buckets={
                "ash_ground_layer": 200,
                "curing_humidity_layer": 200,
                "urushi_coat_layer": 200,
            },
        )
        allocated_ids = [slot.experiment_id for slot in verdict.allocations]
        self.assertIn("exp_high_antler", allocated_ids)
        self.assertIn("exp_coat_parallel", allocated_ids)
        self.assertNotIn("exp_low_humidity", allocated_ids)
        self.assertEqual(len(verdict.preempted), 1)
        self.assertEqual(verdict.preempted[0].experiment_id, "exp_low_humidity")
        self.assertEqual(verdict.preempted[0].reason, "MUTEX_DOMAIN_CONFLICT")
        self.assertEqual(verdict.preempted[0].preempted_by, "exp_high_antler")

    def test_ineligible_high_priority_experiment_does_not_block_lower_priority(self) -> None:
        svc = UrushiOrthoMatrixService(_sample_snapshot(), config_hash="hash_v1", version=1)
        verdict = svc.allocate_slots(
            routing_key="zither_02",
            soundboard_wood="fir",
            ash_ground="ceramic",
            override_buckets={
                "ash_ground_layer": 200,
                "curing_humidity_layer": 200,
                "urushi_coat_layer": 200,
            },
        )
        allocated_ids = {slot.experiment_id for slot in verdict.allocations}
        self.assertEqual(allocated_ids, {"exp_low_humidity", "exp_coat_parallel"})
        self.assertEqual(verdict.preempted, [])

    def test_same_layer_collision_arbitrated_by_priority_and_lexicographic_tiebreak(self) -> None:
        snap = _sample_snapshot()
        snap["experiments"].append(
            {
                "experiment_id": "exp_aaa_same_layer",
                "layer_id": "urushi_coat_layer",
                "mutex_domain": "distinct_domain",
                "priority": 75,
                "bucket_start": 0,
                "bucket_end": 500,
                "allowed_woods": ["paulownia"],
                "allowed_ash": ["deer_antler"],
                "arms": {"control": {"ratio": 1.0, "recipe": "base"}},
            }
        )
        svc = UrushiOrthoMatrixService(snap, config_hash="hash_v1", version=1)
        verdict = svc.allocate_slots(
            routing_key="zither_03",
            soundboard_wood="paulownia",
            ash_ground="deer_antler",
            override_buckets={
                "ash_ground_layer": 900,
                "curing_humidity_layer": 900,
                "urushi_coat_layer": 150,
            },
        )
        self.assertEqual(verdict.allocations[0].experiment_id, "exp_aaa_same_layer")
        self.assertEqual(verdict.preempted[0].experiment_id, "exp_coat_parallel")
        self.assertEqual(verdict.preempted[0].reason, "LAYER_SLOT_COLLISION")

    def test_invalidate_cache_purges_stale_routes_on_config_hash_change(self) -> None:
        svc = UrushiOrthoMatrixService(_sample_snapshot(), config_hash="hash_v1", version=1)
        first = svc.allocate_slots("zither_cache", "paulownia", "deer_antler")
        self.assertEqual(first.config_hash, "hash_v1")
        self.assertEqual(svc.cache_size, 1)

        new_snap = _sample_snapshot()
        new_snap["experiments"][0]["bucket_end"] = 999
        diag = svc.invalidate_cache("hash_v2", 2, new_snap)
        self.assertEqual(diag["cached_config_hash"], "hash_v2")
        self.assertEqual(diag["cached_routes"], 0)
        self.assertEqual(svc.invalidation_count, 1)

        second = svc.allocate_slots("zither_cache", "paulownia", "deer_antler")
        self.assertEqual(second.config_hash, "hash_v2")
        self.assertEqual(second.version, 2)

    def test_rejects_invalid_bucket_range_and_bad_arm_ratio_sum(self) -> None:
        bad_snap = _sample_snapshot()
        bad_snap["experiments"][0]["bucket_start"] = 600
        bad_snap["experiments"][0]["bucket_end"] = 500
        with self.assertRaises(OrthoAllocationConflictError) as ctx1:
            UrushiOrthoMatrixService(bad_snap, "h1", 1)
        self.assertEqual(ctx1.exception.code, "INVALID_BUCKET_RANGE")

        bad_ratio = _sample_snapshot()
        bad_ratio["experiments"][0]["arms"]["control"]["ratio"] = 0.2
        with self.assertRaises(OrthoAllocationConflictError) as ctx2:
            UrushiOrthoMatrixService(bad_ratio, "h1", 1)
        self.assertEqual(ctx2.exception.code, "ARM_RATIO_SUM_INVALID")

    def test_arm_selection_is_deterministic_for_same_routing_key(self) -> None:
        svc = UrushiOrthoMatrixService(_sample_snapshot(), config_hash="hash_v1", version=1)
        v1 = svc.allocate_slots("stable_qin_88", "paulownia", "deer_antler")
        svc._cache_by_key.clear()
        v2 = svc.allocate_slots("stable_qin_88", "paulownia", "deer_antler")
        self.assertEqual(v1.to_dict(), v2.to_dict())


if __name__ == "__main__":
    unittest.main()
