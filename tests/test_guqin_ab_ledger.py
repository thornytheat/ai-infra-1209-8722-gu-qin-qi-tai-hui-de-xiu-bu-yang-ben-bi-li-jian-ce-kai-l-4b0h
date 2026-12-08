from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from guqin_lacquer_ab.guqin_ab_ledger import (
    GENESIS_CHAIN_HASH,
    GuqinAbLedgerService,
)


class TestGuqinAbLedger(unittest.TestCase):
    def test_hash_chain_links_entries_from_genesis(self) -> None:
        ledger = GuqinAbLedgerService(active_config_hash="cfg_v1")
        e1 = ledger.append_entry(
            "DISPATCH_VERDICT",
            {"zither_id": "QIN-1", "artisan": "ART_SHEN"},
            timestamp_utc="2026-06-15T08:00:00Z",
        )
        e2 = ledger.append_entry(
            "GUARDRAIL_CHECK",
            {"batch_id": "B-1", "tripped": False},
            timestamp_utc="2026-06-15T09:00:00Z",
        )
        self.assertEqual(e1.prev_hash, GENESIS_CHAIN_HASH)
        self.assertEqual(e2.prev_hash, e1.entry_hash)
        verif = ledger.verify_chain()
        self.assertTrue(verif.valid)
        self.assertEqual(verif.entry_count, 2)
        self.assertEqual(verif.head_hash, e2.entry_hash)

    def test_verify_chain_detects_payload_tampering(self) -> None:
        ledger = GuqinAbLedgerService(active_config_hash="cfg_v1")
        e1 = ledger.append_entry("DISPATCH_VERDICT", {"zither_id": "QIN-1", "artisan": "ART_A"})
        e2 = ledger.append_entry("DISPATCH_VERDICT", {"zither_id": "QIN-2", "artisan": "ART_B"})
        tampered_e1 = replace(e1, payload={"zither_id": "QIN-1", "artisan": "TAMPERED"})
        verif = ledger.verify_chain([tampered_e1, e2])
        self.assertFalse(verif.valid)
        self.assertEqual(verif.broken_seq, 1)
        self.assertEqual(verif.reason, "PAYLOAD_DIGEST_TAMPERED")

    def test_verify_chain_detects_broken_prev_hash_link(self) -> None:
        ledger = GuqinAbLedgerService(active_config_hash="cfg_v1")
        e1 = ledger.append_entry("DISPATCH_VERDICT", {"zither_id": "QIN-1"})
        e2 = ledger.append_entry("DISPATCH_VERDICT", {"zither_id": "QIN-2"})
        broken_e2 = replace(e2, prev_hash="f" * 64)
        verif = ledger.verify_chain([e1, broken_e2])
        self.assertFalse(verif.valid)
        self.assertEqual(verif.broken_seq, 2)
        self.assertEqual(verif.reason, "PREV_HASH_LINK_BROKEN")

    def test_atomic_export_json_writes_clean_verified_file_without_tmp_leftovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_file = Path(tmp_dir) / "nested" / "ledger_export.json"
            ledger = GuqinAbLedgerService(active_config_hash="cfg_v1")
            ledger.append_entry("DISPATCH_VERDICT", {"zither_id": "QIN-100"})
            written = ledger.atomic_export_json(out_file)
            self.assertEqual(written, out_file)
            self.assertTrue(out_file.is_file())
            tmp_leftovers = list(out_file.parent.glob("*.tmp"))
            self.assertEqual(tmp_leftovers, [])
            doc = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertTrue(doc["chain_verification"]["valid"])
            self.assertEqual(len(doc["entries"]), 1)

    def test_invalidate_cache_records_config_invalidation_event_and_clears_summary_cache(self) -> None:
        ledger = GuqinAbLedgerService(active_config_hash="cfg_v1")
        ledger.append_entry("DISPATCH_VERDICT", {"zither_id": "QIN-1"})
        _ = ledger.summary_document()
        self.assertTrue(ledger.cache_diagnostics()["summary_cache_warm"])

        diag = ledger.invalidate_cache("cfg_v2", 2, {"breaker_tripped": True})
        self.assertEqual(diag["cached_config_hash"], "cfg_v2")
        self.assertEqual(diag["invalidation_count"], 1)
        self.assertFalse(diag["summary_cache_warm"])
        self.assertEqual(ledger.entries()[-1]["event_type"], "CONFIG_INVALIDATION")
        self.assertTrue(ledger.verify_chain().valid)

    def test_entries_limit_slices_tail_records(self) -> None:
        ledger = GuqinAbLedgerService(active_config_hash="cfg_v1")
        for idx in range(5):
            ledger.append_entry("DISPATCH_VERDICT", {"seq_idx": idx})
        tail = ledger.entries(limit=2)
        self.assertEqual(len(tail), 2)
        self.assertEqual(tail[0]["payload"]["seq_idx"], 3)
        self.assertEqual(tail[1]["payload"]["seq_idx"], 4)


if __name__ == "__main__":
    unittest.main()
