from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from guqin_lacquer_ab.guqin_ab_ledger import GuqinAbLedgerService
from guqin_lacquer_ab.lacquer_exp_registry import (
    LacquerExpRegistryService,
    RegistryPolicyError,
)
from guqin_lacquer_ab.lacquer_wal_db import (
    LacquerWalStore,
    OptimisticLockConflictError,
    ReadOnlyStorageError,
)
from guqin_lacquer_ab.peel_fault_breaker import PeelFaultBreakerService
from guqin_lacquer_ab.urushi_ortho_matrix import UrushiOrthoMatrixService


def _seed_snapshot() -> dict:
    return {
        "suite_id": "guqin_urushi_ortho_v1",
        "version": 1,
        "baseline_craft_id": "TRAD_DEER_ANTLER_BASELINE",
        "bucket_modulus": 1000,
        "layers": [
            {"layer_id": "ash_ground_layer", "layer_salt": "salt_ash_v1"},
            {"layer_id": "curing_humidity_layer", "layer_salt": "salt_rh_v1"},
        ],
        "experiments": [
            {
                "experiment_id": "exp_antler_graded",
                "layer_id": "ash_ground_layer",
                "mutex_domain": "ash_moisture_mutex",
                "priority": 90,
                "bucket_start": 0,
                "bucket_end": 500,
                "allowed_woods": ["paulownia"],
                "allowed_ash": ["deer_antler"],
                "arms": {
                    "control": {"ratio": 0.5, "recipe": "uniform"},
                    "treatment": {"ratio": 0.5, "recipe": "graded"},
                },
            }
        ],
        "guardrail_policy": {
            "window_start_utc": "2026-01-01T00:00:00Z",
            "window_end_utc": "2028-01-01T00:00:00Z",
            "max_crack_rate": 0.045,
            "max_peel_rate": 0.030,
            "srm_alpha": 0.001,
            "min_observations": 20,
        },
    }


class TestLacquerExpRegistry(unittest.TestCase):
    def test_optimistic_lock_begin_immediate_rejects_stale_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = LacquerWalStore(Path(tmp_dir) / "registry.sqlite", _seed_snapshot())
            registry = LacquerExpRegistryService(store)
            try:
                new_snap = _seed_snapshot()
                new_snap["experiments"][0]["bucket_end"] = 650
                res_v2 = registry.publish_version(expected_version=1, new_snapshot=new_snap)
                self.assertEqual(res_v2.version, 2)

                with self.assertRaises(OptimisticLockConflictError) as ctx:
                    registry.publish_version(expected_version=1, new_snapshot=new_snap)
                self.assertEqual(ctx.exception.expected_version, 1)
                self.assertEqual(ctx.exception.actual_version, 2)
            finally:
                store.close()

    def test_blocker_file_triggers_readonly_fallback_and_blocks_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            blocker = Path(tmp_dir) / "blocker"
            blocker.write_text("x", encoding="utf-8")
            db_path = blocker / "nested.sqlite"

            store = LacquerWalStore(db_path, _seed_snapshot())
            registry = LacquerExpRegistryService(store)
            self.assertEqual(store.storage_mode, "readonly_fallback")
            self.assertTrue(registry.is_readonly)
            active = registry.get_active_record()
            self.assertEqual(active.version, 1)

            with self.assertRaises(ReadOnlyStorageError):
                registry.publish_version(expected_version=1, new_snapshot=_seed_snapshot())

    def test_publish_broadcasts_config_hash_invalidation_to_three_downstream_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = LacquerWalStore(Path(tmp_dir) / "registry.sqlite", _seed_snapshot())
            ortho = UrushiOrthoMatrixService()
            breaker = PeelFaultBreakerService()
            ledger = GuqinAbLedgerService()

            registry = LacquerExpRegistryService(store)
            registry.register_subscriber("urushi_ortho_matrix", ortho)
            registry.register_subscriber("peel_fault_breaker", breaker)
            registry.register_subscriber("guqin_ab_ledger", ledger)
            try:
                v1_hash = registry.get_active_record().config_hash
                self.assertEqual(ortho.cached_config_hash, v1_hash)
                self.assertEqual(breaker.cached_config_hash, v1_hash)
                self.assertEqual(ledger.active_config_hash, v1_hash)

                updated = json.loads(json.dumps(_seed_snapshot()))
                updated["experiments"][0]["bucket_end"] = 800
                res = registry.publish_version(expected_version=1, new_snapshot=updated)

                self.assertNotEqual(res.config_hash, v1_hash)
                self.assertEqual(
                    set(res.broadcast.notified_modules),
                    {"urushi_ortho_matrix", "peel_fault_breaker", "guqin_ab_ledger"},
                )
                self.assertEqual(ortho.cached_config_hash, res.config_hash)
                self.assertEqual(breaker.cached_config_hash, res.config_hash)
                self.assertEqual(ledger.active_config_hash, res.config_hash)
                self.assertEqual(ortho.invalidation_count, 2)
                self.assertEqual(breaker.invalidation_count, 2)
                self.assertEqual(ledger.invalidation_count, 2)
            finally:
                store.close()

    def test_trip_and_rollback_propagate_breaker_state_and_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = LacquerWalStore(Path(tmp_dir) / "registry.sqlite", _seed_snapshot())
            ortho = UrushiOrthoMatrixService()
            breaker = PeelFaultBreakerService()
            ledger = GuqinAbLedgerService()
            registry = LacquerExpRegistryService(store)
            registry.register_subscriber("urushi_ortho_matrix", ortho)
            registry.register_subscriber("peel_fault_breaker", breaker)
            registry.register_subscriber("guqin_ab_ledger", ledger)
            try:
                trip_res = registry.trip_breaker(expected_version=1, reason="CRACK_SURGE")
                self.assertEqual(trip_res.version, 2)
                self.assertTrue(trip_res.breaker_tripped)
                self.assertTrue(breaker.is_globally_tripped)

                rb_res = registry.rollback_to_version(expected_version=2, target_version=1)
                self.assertEqual(rb_res.version, 3)
                self.assertFalse(rb_res.breaker_tripped)
                self.assertFalse(breaker.is_globally_tripped)
                self.assertEqual(ortho.cached_config_hash, rb_res.config_hash)
                self.assertEqual(ledger.active_config_hash, rb_res.config_hash)
            finally:
                store.close()

    def test_wal_journal_mode_enabled_and_persists_across_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_file = Path(tmp_dir) / "registry.sqlite"
            store1 = LacquerWalStore(db_file, _seed_snapshot())
            reg1 = LacquerExpRegistryService(store1)
            snap_v2 = _seed_snapshot()
            snap_v2["experiments"][0]["priority"] = 99
            reg1.publish_version(expected_version=1, new_snapshot=snap_v2)
            mode_row = store1._conn.execute("PRAGMA journal_mode;").fetchone()
            self.assertEqual(str(mode_row[0]).lower(), "wal")
            store1.close()

            store2 = LacquerWalStore(db_file, _seed_snapshot())
            reg2 = LacquerExpRegistryService(store2)
            self.assertEqual(reg2.get_active_record().version, 2)
            store2.close()

    def test_rejects_snapshot_with_unknown_experiment_layer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = LacquerWalStore(Path(tmp_dir) / "registry.sqlite", _seed_snapshot())
            reg = LacquerExpRegistryService(store)
            try:
                bad = _seed_snapshot()
                bad["experiments"][0]["layer_id"] = "nonexistent_layer"
                with self.assertRaises(RegistryPolicyError) as ctx:
                    reg.publish_version(expected_version=1, new_snapshot=bad)
                self.assertEqual(ctx.exception.code, "UNKNOWN_EXPERIMENT_LAYER")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
