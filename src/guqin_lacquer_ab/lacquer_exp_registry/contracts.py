from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


class RegistryPolicyError(ValueError):
    """Raised when experiment registry publish or rollback parameters are invalid."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class RegistrySubscriber(Protocol):
    """Protocol implemented by downstream caches invalidated on config_hash changes."""

    def invalidate_cache(
        self, new_config_hash: str, version: int, snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class InvalidationBroadcastReport:
    new_config_hash: str
    version: int
    notified_modules: tuple[str, ...]
    module_diagnostics: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "new_config_hash": self.new_config_hash,
            "version": self.version,
            "notified_modules": list(self.notified_modules),
            "module_diagnostics": dict(self.module_diagnostics),
        }


@dataclass(frozen=True)
class RegistryOperationResult:
    action: str
    suite_id: str
    version: int
    config_hash: str
    status: str
    breaker_tripped: bool
    breaker_reason: str
    storage_mode: str
    broadcast: InvalidationBroadcastReport
    snapshot: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "suite_id": self.suite_id,
            "version": self.version,
            "config_hash": self.config_hash,
            "status": self.status,
            "breaker_tripped": self.breaker_tripped,
            "breaker_reason": self.breaker_reason,
            "storage_mode": self.storage_mode,
            "broadcast": self.broadcast.to_dict(),
            "snapshot": self.snapshot,
        }
