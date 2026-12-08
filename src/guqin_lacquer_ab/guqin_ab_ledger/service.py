from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .contracts import (
    GENESIS_CHAIN_HASH,
    LedgerChainVerification,
    LedgerEntry,
)


def _canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _compute_entry_hash(
    prev_hash: str,
    seq: int,
    event_type: str,
    config_hash: str,
    timestamp_utc: str,
    payload_digest: str,
) -> str:
    material = f"{prev_hash}|{seq}|{event_type}|{config_hash}|{timestamp_utc}|{payload_digest}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class GuqinAbLedgerService:
    """Append-only SHA-256 hash-chain audit ledger with atomic temp+fsync+replace export."""

    def __init__(self, active_config_hash: str = "uninitialized") -> None:
        self._entries: list[LedgerEntry] = []
        self._active_config_hash: str = active_config_hash
        self._invalidation_count: int = 0
        self._last_invalidated_from: str = ""
        self._cached_export_summary: dict[str, Any] | None = None

    @property
    def active_config_hash(self) -> str:
        return self._active_config_hash

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    def cache_diagnostics(self) -> dict[str, Any]:
        return {
            "cached_config_hash": self._active_config_hash,
            "entry_count": len(self._entries),
            "head_hash": self.head_hash,
            "invalidation_count": self._invalidation_count,
            "last_invalidated_from": self._last_invalidated_from,
            "summary_cache_warm": self._cached_export_summary is not None,
        }

    def invalidate_cache(
        self, new_config_hash: str, version: int, snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        self._last_invalidated_from = self._active_config_hash
        self._active_config_hash = new_config_hash
        self._cached_export_summary = None
        self._invalidation_count += 1
        self.append_entry(
            event_type="CONFIG_INVALIDATION",
            payload={
                "previous_config_hash": self._last_invalidated_from,
                "new_config_hash": new_config_hash,
                "version": version,
                "breaker_tripped": bool(snapshot.get("breaker_tripped", False)),
            },
            config_hash=new_config_hash,
        )
        return self.cache_diagnostics()

    @property
    def head_hash(self) -> str:
        return self._entries[-1].entry_hash if self._entries else GENESIS_CHAIN_HASH

    def append_entry(
        self,
        event_type: str,
        payload: dict[str, Any],
        config_hash: str | None = None,
        timestamp_utc: str | None = None,
    ) -> LedgerEntry:
        seq = len(self._entries) + 1
        cfg_hash = config_hash or self._active_config_hash
        ts_utc = timestamp_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload_copy = json.loads(_canonical_json(payload))
        payload_digest = hashlib.sha256(_canonical_json(payload_copy).encode("utf-8")).hexdigest()
        prev_hash = self.head_hash
        entry_hash = _compute_entry_hash(
            prev_hash=prev_hash,
            seq=seq,
            event_type=event_type,
            config_hash=cfg_hash,
            timestamp_utc=ts_utc,
            payload_digest=payload_digest,
        )
        entry = LedgerEntry(
            seq=seq,
            event_type=event_type,
            config_hash=cfg_hash,
            timestamp_utc=ts_utc,
            payload=payload_copy,
            payload_digest=payload_digest,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
        )
        self._entries.append(entry)
        self._cached_export_summary = None
        return entry

    def verify_chain(self, entries: list[LedgerEntry] | None = None) -> LedgerChainVerification:
        target = self._entries if entries is None else entries
        expected_prev = GENESIS_CHAIN_HASH
        for expected_seq, entry in enumerate(target, start=1):
            if entry.seq != expected_seq:
                return LedgerChainVerification(
                    valid=False,
                    entry_count=len(target),
                    head_hash=self.head_hash,
                    broken_seq=entry.seq,
                    reason=f"SEQUENCE_MISMATCH:expected_{expected_seq}_got_{entry.seq}",
                )
            if entry.prev_hash != expected_prev:
                return LedgerChainVerification(
                    valid=False,
                    entry_count=len(target),
                    head_hash=self.head_hash,
                    broken_seq=entry.seq,
                    reason="PREV_HASH_LINK_BROKEN",
                )
            actual_payload_digest = hashlib.sha256(
                _canonical_json(entry.payload).encode("utf-8")
            ).hexdigest()
            if actual_payload_digest != entry.payload_digest:
                return LedgerChainVerification(
                    valid=False,
                    entry_count=len(target),
                    head_hash=self.head_hash,
                    broken_seq=entry.seq,
                    reason="PAYLOAD_DIGEST_TAMPERED",
                )
            recomputed = _compute_entry_hash(
                prev_hash=entry.prev_hash,
                seq=entry.seq,
                event_type=entry.event_type,
                config_hash=entry.config_hash,
                timestamp_utc=entry.timestamp_utc,
                payload_digest=entry.payload_digest,
            )
            if recomputed != entry.entry_hash:
                return LedgerChainVerification(
                    valid=False,
                    entry_count=len(target),
                    head_hash=self.head_hash,
                    broken_seq=entry.seq,
                    reason="ENTRY_HASH_TAMPERED",
                )
            expected_prev = entry.entry_hash
        return LedgerChainVerification(
            valid=True,
            entry_count=len(target),
            head_hash=expected_prev,
            broken_seq=None,
            reason="OK",
        )

    def entries(self, limit: int | None = None) -> list[dict[str, Any]]:
        selected = self._entries if limit is None else self._entries[-limit:]
        return [e.to_dict() for e in selected]

    def summary_document(self) -> dict[str, Any]:
        if self._cached_export_summary is None:
            verification = self.verify_chain()
            self._cached_export_summary = {
                "active_config_hash": self._active_config_hash,
                "chain_verification": verification.to_dict(),
                "entries": [e.to_dict() for e in self._entries],
            }
        return self._cached_export_summary

    def atomic_export_json(self, output_path: str | Path) -> Path:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        doc = self.summary_document()
        serialized = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(dest.parent),
                prefix=f".{dest.stem}_",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(serialized)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, dest)
            dir_fd = os.open(str(dest.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            except OSError:
                pass
            finally:
                os.close(dir_fd)
            return dest
        except Exception:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
