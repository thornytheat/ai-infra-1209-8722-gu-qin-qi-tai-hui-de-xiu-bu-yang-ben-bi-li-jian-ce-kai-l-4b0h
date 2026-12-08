from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ProbeStatusCode(str, Enum):
    OK = "OK"
    EMPTY_RELEVANT_SET = "EMPTY_RELEVANT_SET"
    EMPTY_PREDICTIONS = "EMPTY_PREDICTIONS"
    ALL_NEGATIVE_BUCKET = "ALL_NEGATIVE_BUCKET"


@dataclass(frozen=True)
class ProbeSliceInput:
    slice_id: str
    relevant_artisans: tuple[str, ...]
    predicted_artisans: tuple[str, ...]
    outcome_labels: dict[str, int] = field(default_factory=dict)
    uplift_scores: dict[str, float] = field(default_factory=dict)
    crack_rate: float = 0.0
    max_crack_rate: float = 0.045

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProbeSliceInput:
        return cls(
            slice_id=str(data.get("slice_id", "default_slice")),
            relevant_artisans=tuple(str(x) for x in data.get("relevant_artisans", ())),
            predicted_artisans=tuple(str(x) for x in data.get("predicted_artisans", ())),
            outcome_labels={str(k): int(v) for k, v in (data.get("outcome_labels") or {}).items()},
            uplift_scores={str(k): float(v) for k, v in (data.get("uplift_scores") or {}).items()},
            crack_rate=float(data.get("crack_rate", 0.0)),
            max_crack_rate=float(data.get("max_crack_rate", 0.045)),
        )


@dataclass(frozen=True)
class ProbeSliceReport:
    slice_id: str
    status_code: ProbeStatusCode
    k: int
    recall_at_k: float | None
    ndcg_at_k: float | None
    mean_uplift: float | None
    positive_hit_count: int
    guardrail_pass: bool
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slice_id": self.slice_id,
            "status_code": self.status_code.value,
            "k": self.k,
            "recall_at_k": None if self.recall_at_k is None else round(self.recall_at_k, 6),
            "ndcg_at_k": None if self.ndcg_at_k is None else round(self.ndcg_at_k, 6),
            "mean_uplift": None if self.mean_uplift is None else round(self.mean_uplift, 6),
            "positive_hit_count": self.positive_hit_count,
            "guardrail_pass": self.guardrail_pass,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ProbeAggregateReport:
    total_slices: int
    ok_slices: int
    degenerate_slices: int
    mean_recall_at_k: float | None
    mean_ndcg_at_k: float | None
    guardrail_pass_rate: float
    status_counts: dict[str, int]
    slice_reports: list[ProbeSliceReport]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_slices": self.total_slices,
            "ok_slices": self.ok_slices,
            "degenerate_slices": self.degenerate_slices,
            "mean_recall_at_k": None
            if self.mean_recall_at_k is None
            else round(self.mean_recall_at_k, 6),
            "mean_ndcg_at_k": None
            if self.mean_ndcg_at_k is None
            else round(self.mean_ndcg_at_k, 6),
            "guardrail_pass_rate": round(self.guardrail_pass_rate, 6),
            "status_counts": dict(self.status_counts),
            "slice_reports": [r.to_dict() for r in self.slice_reports],
        }
