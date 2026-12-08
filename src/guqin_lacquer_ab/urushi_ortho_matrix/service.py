from __future__ import annotations

import hashlib
from typing import Any

from .contracts import (
    AllocatedLayerSlot,
    ExperimentArmSpec,
    LayerDefinition,
    OrthoAllocationConflictError,
    OrthoExperimentSpec,
    OrthoRoutingVerdict,
    PreemptedExperimentNote,
)


def _compute_bucket(salt: str, routing_key: str, modulus: int) -> int:
    digest = hashlib.sha256(f"{salt}:{routing_key}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % modulus


def _select_arm(experiment: OrthoExperimentSpec, routing_key: str) -> ExperimentArmSpec:
    digest = hashlib.sha256(
        f"{experiment.experiment_id}:arm:{routing_key}".encode("utf-8")
    ).digest()
    unit_val = int.from_bytes(digest[:8], "big") / float(1 << 64)
    cumulative = 0.0
    for arm in experiment.arms:
        cumulative += arm.ratio
        if unit_val < cumulative:
            return arm
    return experiment.arms[-1]


class UrushiOrthoMatrixService:
    """Orthogonal layer allocator with deterministic mutex priority arbitration."""

    def __init__(
        self,
        initial_snapshot: dict[str, Any] | None = None,
        config_hash: str = "uninitialized",
        version: int = 0,
    ) -> None:
        self._cached_config_hash: str = config_hash
        self._version: int = version
        self._modulus: int = 1000
        self._layers: dict[str, LayerDefinition] = {}
        self._experiments: list[OrthoExperimentSpec] = []
        self._cache_by_key: dict[tuple[str, str, str, str], OrthoRoutingVerdict] = {}
        self._invalidation_count: int = 0
        self._last_invalidated_from: str = ""
        if initial_snapshot is not None:
            self._compile_snapshot(initial_snapshot, config_hash, version)

    @property
    def cached_config_hash(self) -> str:
        return self._cached_config_hash

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    @property
    def cache_size(self) -> int:
        return len(self._cache_by_key)

    def cache_diagnostics(self) -> dict[str, Any]:
        return {
            "cached_config_hash": self._cached_config_hash,
            "version": self._version,
            "layer_count": len(self._layers),
            "experiment_count": len(self._experiments),
            "cached_routes": len(self._cache_by_key),
            "invalidation_count": self._invalidation_count,
            "last_invalidated_from": self._last_invalidated_from,
        }

    def _compile_snapshot(
        self, snapshot: dict[str, Any], config_hash: str, version: int
    ) -> None:
        modulus = int(snapshot.get("bucket_modulus", 1000))
        if modulus <= 0:
            raise OrthoAllocationConflictError("INVALID_MODULUS", "bucket_modulus must be > 0")
        layers: dict[str, LayerDefinition] = {}
        for item in snapshot.get("layers", []):
            layer = LayerDefinition.from_dict(item)
            if layer.layer_id in layers:
                raise OrthoAllocationConflictError(
                    "DUPLICATE_LAYER", f"Duplicate layer_id '{layer.layer_id}'"
                )
            layers[layer.layer_id] = layer

        experiments: list[OrthoExperimentSpec] = []
        seen_ids: set[str] = set()
        for exp_raw in snapshot.get("experiments", []):
            exp = OrthoExperimentSpec.from_dict(exp_raw, modulus=modulus)
            if exp.layer_id not in layers:
                raise OrthoAllocationConflictError(
                    "UNKNOWN_LAYER",
                    f"Experiment '{exp.experiment_id}' references unknown layer '{exp.layer_id}'",
                )
            if exp.experiment_id in seen_ids:
                raise OrthoAllocationConflictError(
                    "DUPLICATE_EXPERIMENT", f"Duplicate experiment_id '{exp.experiment_id}'"
                )
            seen_ids.add(exp.experiment_id)
            experiments.append(exp)

        self._modulus = modulus
        self._layers = layers
        self._experiments = experiments
        self._cached_config_hash = config_hash
        self._version = version

    def invalidate_cache(
        self, new_config_hash: str, version: int, snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        self._last_invalidated_from = self._cached_config_hash
        self._cache_by_key.clear()
        self._compile_snapshot(snapshot, new_config_hash, version)
        self._invalidation_count += 1
        return self.cache_diagnostics()

    def layer_salts(self) -> dict[str, str]:
        return {lid: layer.layer_salt for lid, layer in self._layers.items()}

    def _is_eligible(
        self, exp: OrthoExperimentSpec, soundboard_wood: str, ash_ground: str
    ) -> bool:
        if exp.allowed_woods and soundboard_wood not in exp.allowed_woods:
            return False
        if exp.allowed_ash and ash_ground not in exp.allowed_ash:
            return False
        return True

    def allocate_slots(
        self,
        routing_key: str,
        soundboard_wood: str,
        ash_ground: str,
        override_buckets: dict[str, int] | None = None,
    ) -> OrthoRoutingVerdict:
        if override_buckets is None:
            cache_key = (self._cached_config_hash, routing_key, soundboard_wood, ash_ground)
            cached = self._cache_by_key.get(cache_key)
            if cached is not None:
                return cached

        layer_buckets: dict[str, int] = {}
        for layer_id, layer_def in sorted(self._layers.items()):
            if override_buckets is not None and layer_id in override_buckets:
                layer_buckets[layer_id] = int(override_buckets[layer_id]) % self._modulus
            else:
                layer_buckets[layer_id] = _compute_bucket(
                    layer_def.layer_salt, routing_key, self._modulus
                )

        candidates: list[OrthoExperimentSpec] = []
        for exp in self._experiments:
            if not self._is_eligible(exp, soundboard_wood, ash_ground):
                continue
            bucket = layer_buckets[exp.layer_id]
            if exp.bucket_start <= bucket < exp.bucket_end:
                candidates.append(exp)

        # Deterministic arbitration: higher priority wins, tie-broken by lexicographic experiment_id.
        candidates.sort(key=lambda e: (-e.priority, e.experiment_id))

        winner_by_layer: dict[str, OrthoExperimentSpec] = {}
        winner_by_mutex: dict[str, OrthoExperimentSpec] = {}
        allocations: list[AllocatedLayerSlot] = []
        preempted: list[PreemptedExperimentNote] = []

        for exp in candidates:
            layer_winner = winner_by_layer.get(exp.layer_id)
            if layer_winner is not None:
                preempted.append(
                    PreemptedExperimentNote(
                        experiment_id=exp.experiment_id,
                        layer_id=exp.layer_id,
                        mutex_domain=exp.mutex_domain,
                        priority=exp.priority,
                        reason="LAYER_SLOT_COLLISION",
                        preempted_by=layer_winner.experiment_id,
                    )
                )
                continue

            mutex_winner = winner_by_mutex.get(exp.mutex_domain)
            if mutex_winner is not None:
                preempted.append(
                    PreemptedExperimentNote(
                        experiment_id=exp.experiment_id,
                        layer_id=exp.layer_id,
                        mutex_domain=exp.mutex_domain,
                        priority=exp.priority,
                        reason="MUTEX_DOMAIN_CONFLICT",
                        preempted_by=mutex_winner.experiment_id,
                    )
                )
                continue

            winner_by_layer[exp.layer_id] = exp
            winner_by_mutex[exp.mutex_domain] = exp
            arm = _select_arm(exp, routing_key)
            allocations.append(
                AllocatedLayerSlot(
                    layer_id=exp.layer_id,
                    bucket=layer_buckets[exp.layer_id],
                    experiment_id=exp.experiment_id,
                    mutex_domain=exp.mutex_domain,
                    priority=exp.priority,
                    arm_id=arm.arm_id,
                    recipe=arm.recipe,
                )
            )

        verdict = OrthoRoutingVerdict(
            routing_key=routing_key,
            config_hash=self._cached_config_hash,
            version=self._version,
            allocations=allocations,
            preempted=preempted,
            layer_buckets=layer_buckets,
        )
        if override_buckets is None:
            cache_key = (self._cached_config_hash, routing_key, soundboard_wood, ash_ground)
            self._cache_by_key[cache_key] = verdict
        return verdict
