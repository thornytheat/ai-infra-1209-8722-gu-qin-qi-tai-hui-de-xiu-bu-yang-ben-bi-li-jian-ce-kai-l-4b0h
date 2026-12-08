from __future__ import annotations

import json
from typing import Any

from guqin_lacquer_ab.lacquer_wal_db import (
    LacquerWalStore,
    SuiteSnapshotRecord,
)

from .contracts import (
    InvalidationBroadcastReport,
    RegistryOperationResult,
    RegistryPolicyError,
    RegistrySubscriber,
)


class LacquerExpRegistryService:
    """Manages versioned guqin experiment suites and broadcasts config_hash invalidation."""

    def __init__(
        self,
        store: LacquerWalStore,
        suite_id: str = "guqin_urushi_ortho_v1",
        subscribers: dict[str, RegistrySubscriber] | None = None,
    ) -> None:
        self._store = store
        self._suite_id = suite_id
        self._subscribers: dict[str, RegistrySubscriber] = dict(subscribers or {})

    @property
    def suite_id(self) -> str:
        return self._suite_id

    @property
    def storage_mode(self) -> str:
        return self._store.storage_mode

    @property
    def is_readonly(self) -> bool:
        return self._store.is_readonly

    def register_subscriber(self, module_name: str, subscriber: RegistrySubscriber) -> None:
        self._subscribers[module_name] = subscriber
        active = self.get_active_record()
        subscriber.invalidate_cache(active.config_hash, active.version, active.snapshot)

    def registered_subscribers(self) -> tuple[str, ...]:
        return tuple(self._subscribers.keys())

    def get_active_record(self) -> SuiteSnapshotRecord:
        return self._store.get_active(self._suite_id)

    def list_history(self) -> list[dict[str, Any]]:
        return [rec.to_dict() for rec in self._store.list_versions(self._suite_id)]

    def _broadcast_invalidation(self, record: SuiteSnapshotRecord) -> InvalidationBroadcastReport:
        diagnostics: dict[str, dict[str, Any]] = {}
        notified: list[str] = []
        for module_name, subscriber in self._subscribers.items():
            diag = subscriber.invalidate_cache(
                record.config_hash, record.version, record.snapshot
            )
            diagnostics[module_name] = diag
            notified.append(module_name)
        return InvalidationBroadcastReport(
            new_config_hash=record.config_hash,
            version=record.version,
            notified_modules=tuple(notified),
            module_diagnostics=diagnostics,
        )

    def _validate_snapshot_payload(self, snapshot: dict[str, Any]) -> None:
        if not isinstance(snapshot.get("layers"), list) or not snapshot["layers"]:
            raise RegistryPolicyError(
                "INVALID_LAYERS", "Experiment snapshot must define a non-empty 'layers' list"
            )
        if not isinstance(snapshot.get("experiments"), list):
            raise RegistryPolicyError(
                "INVALID_EXPERIMENTS", "Experiment snapshot must define an 'experiments' list"
            )
        layer_ids = {str(item.get("layer_id", "")) for item in snapshot["layers"]}
        for exp in snapshot["experiments"]:
            if str(exp.get("layer_id", "")) not in layer_ids:
                raise RegistryPolicyError(
                    "UNKNOWN_EXPERIMENT_LAYER",
                    f"Experiment '{exp.get('experiment_id')}' targets unknown layer '{exp.get('layer_id')}'",
                )

    def publish_version(
        self,
        expected_version: int,
        new_snapshot: dict[str, Any],
        status: str = "ACTIVE",
    ) -> RegistryOperationResult:
        self._validate_snapshot_payload(new_snapshot)
        committed = self._store.commit_new_version(
            suite_id=self._suite_id,
            expected_version=int(expected_version),
            new_snapshot=new_snapshot,
            status=status,
            breaker_tripped=bool(new_snapshot.get("breaker_tripped", False)),
            breaker_reason=str(new_snapshot.get("breaker_reason", "")),
        )
        broadcast = self._broadcast_invalidation(committed)
        return RegistryOperationResult(
            action="publish",
            suite_id=self._suite_id,
            version=committed.version,
            config_hash=committed.config_hash,
            status=committed.status,
            breaker_tripped=committed.breaker_tripped,
            breaker_reason=committed.breaker_reason,
            storage_mode=self._store.storage_mode,
            broadcast=broadcast,
            snapshot=committed.snapshot,
        )

    def rollback_to_version(
        self, expected_version: int, target_version: int
    ) -> RegistryOperationResult:
        target = self._store.get_version(self._suite_id, int(target_version))
        restored_snapshot = json.loads(json.dumps(target.snapshot))
        restored_snapshot["breaker_tripped"] = False
        restored_snapshot["breaker_reason"] = ""
        committed = self._store.commit_new_version(
            suite_id=self._suite_id,
            expected_version=int(expected_version),
            new_snapshot=restored_snapshot,
            status="ACTIVE",
            breaker_tripped=False,
            breaker_reason=f"ROLLBACK_TO_V{target_version}",
        )
        broadcast = self._broadcast_invalidation(committed)
        return RegistryOperationResult(
            action="rollback",
            suite_id=self._suite_id,
            version=committed.version,
            config_hash=committed.config_hash,
            status=committed.status,
            breaker_tripped=committed.breaker_tripped,
            breaker_reason=committed.breaker_reason,
            storage_mode=self._store.storage_mode,
            broadcast=broadcast,
            snapshot=committed.snapshot,
        )

    def trip_breaker(
        self, expected_version: int, reason: str
    ) -> RegistryOperationResult:
        clean_reason = str(reason).strip() or "CRACK_RATE_GUARDRAIL_TRIP"
        active = self.get_active_record()
        tripped_snapshot = json.loads(json.dumps(active.snapshot))
        tripped_snapshot["breaker_tripped"] = True
        tripped_snapshot["breaker_reason"] = clean_reason
        committed = self._store.commit_new_version(
            suite_id=self._suite_id,
            expected_version=int(expected_version),
            new_snapshot=tripped_snapshot,
            status="ACTIVE",
            breaker_tripped=True,
            breaker_reason=clean_reason,
        )
        broadcast = self._broadcast_invalidation(committed)
        return RegistryOperationResult(
            action="trip",
            suite_id=self._suite_id,
            version=committed.version,
            config_hash=committed.config_hash,
            status=committed.status,
            breaker_tripped=committed.breaker_tripped,
            breaker_reason=committed.breaker_reason,
            storage_mode=self._store.storage_mode,
            broadcast=broadcast,
            snapshot=committed.snapshot,
        )
