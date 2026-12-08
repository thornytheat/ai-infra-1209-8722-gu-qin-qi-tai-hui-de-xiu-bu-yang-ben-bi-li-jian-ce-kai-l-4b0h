from __future__ import annotations

from dataclasses import dataclass
from typing import Any


GENESIS_CHAIN_HASH = "0" * 64


class LedgerIntegrityError(RuntimeError):
    """Raised when hash-chain ledger verification detects tampering or broken links."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


@dataclass(frozen=True)
class LedgerEntry:
    seq: int
    event_type: str
    config_hash: str
    timestamp_utc: str
    payload: dict[str, Any]
    payload_digest: str
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "config_hash": self.config_hash,
            "timestamp_utc": self.timestamp_utc,
            "payload": self.payload,
            "payload_digest": self.payload_digest,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


@dataclass(frozen=True)
class LedgerChainVerification:
    valid: bool
    entry_count: int
    head_hash: str
    broken_seq: int | None = None
    reason: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "entry_count": self.entry_count,
            "head_hash": self.head_hash,
            "broken_seq": self.broken_seq,
            "reason": self.reason,
        }
