from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class OrthoAllocationConflictError(ValueError):
    """Raised when orthogonal matrix configuration itself is structurally invalid."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


@dataclass(frozen=True)
class LayerDefinition:
    layer_id: str
    layer_salt: str
    description: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LayerDefinition:
        return cls(
            layer_id=str(data["layer_id"]),
            layer_salt=str(data["layer_salt"]),
            description=str(data.get("description", "")),
        )


@dataclass(frozen=True)
class ExperimentArmSpec:
    arm_id: str
    ratio: float
    recipe: str

    def to_dict(self) -> dict[str, Any]:
        return {"arm_id": self.arm_id, "ratio": self.ratio, "recipe": self.recipe}


@dataclass(frozen=True)
class OrthoExperimentSpec:
    experiment_id: str
    layer_id: str
    mutex_domain: str
    priority: int
    bucket_start: int
    bucket_end: int
    allowed_woods: tuple[str, ...]
    allowed_ash: tuple[str, ...]
    arms: tuple[ExperimentArmSpec, ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any], modulus: int = 1000) -> OrthoExperimentSpec:
        b_start = int(data["bucket_start"])
        b_end = int(data["bucket_end"])
        if not (0 <= b_start < b_end <= modulus):
            raise OrthoAllocationConflictError(
                "INVALID_BUCKET_RANGE",
                f"Experiment {data.get('experiment_id')} has invalid bucket range [{b_start}, {b_end}) for modulus {modulus}",
            )
        arms_raw = data.get("arms") or {}
        if not isinstance(arms_raw, dict) or not arms_raw:
            raise OrthoAllocationConflictError(
                "EMPTY_ARMS", f"Experiment {data.get('experiment_id')} defines no arms"
            )
        arm_specs: list[ExperimentArmSpec] = []
        ratio_sum = 0.0
        for arm_id, arm_cfg in arms_raw.items():
            ratio = float(arm_cfg["ratio"])
            if ratio <= 0.0:
                raise OrthoAllocationConflictError(
                    "NON_POSITIVE_ARM_RATIO",
                    f"Arm {arm_id} in {data.get('experiment_id')} has ratio {ratio}",
                )
            ratio_sum += ratio
            arm_specs.append(
                ExperimentArmSpec(
                    arm_id=str(arm_id),
                    ratio=ratio,
                    recipe=str(arm_cfg.get("recipe", arm_id)),
                )
            )
        if abs(ratio_sum - 1.0) > 1e-6:
            raise OrthoAllocationConflictError(
                "ARM_RATIO_SUM_INVALID",
                f"Experiment {data.get('experiment_id')} arm ratios sum to {ratio_sum}, expected 1.0",
            )
        return cls(
            experiment_id=str(data["experiment_id"]),
            layer_id=str(data["layer_id"]),
            mutex_domain=str(data["mutex_domain"]),
            priority=int(data["priority"]),
            bucket_start=b_start,
            bucket_end=b_end,
            allowed_woods=tuple(str(w) for w in data.get("allowed_woods", ())),
            allowed_ash=tuple(str(a) for a in data.get("allowed_ash", ())),
            arms=tuple(arm_specs),
        )


@dataclass(frozen=True)
class PreemptedExperimentNote:
    experiment_id: str
    layer_id: str
    mutex_domain: str
    priority: int
    reason: str
    preempted_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "layer_id": self.layer_id,
            "mutex_domain": self.mutex_domain,
            "priority": self.priority,
            "reason": self.reason,
            "preempted_by": self.preempted_by,
        }


@dataclass(frozen=True)
class AllocatedLayerSlot:
    layer_id: str
    bucket: int
    experiment_id: str
    mutex_domain: str
    priority: int
    arm_id: str
    recipe: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer_id": self.layer_id,
            "bucket": self.bucket,
            "experiment_id": self.experiment_id,
            "mutex_domain": self.mutex_domain,
            "priority": self.priority,
            "arm_id": self.arm_id,
            "recipe": self.recipe,
        }


@dataclass(frozen=True)
class OrthoRoutingVerdict:
    routing_key: str
    config_hash: str
    version: int
    allocations: list[AllocatedLayerSlot]
    preempted: list[PreemptedExperimentNote] = field(default_factory=list)
    layer_buckets: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "routing_key": self.routing_key,
            "config_hash": self.config_hash,
            "version": self.version,
            "allocations": [slot.to_dict() for slot in self.allocations],
            "preempted": [note.to_dict() for note in self.preempted],
            "layer_buckets": dict(self.layer_buckets),
        }
