from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class TelemetryInputError(ValueError):
    """Raised when crackle telemetry or SRM arm count inputs are malformed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


@dataclass(frozen=True)
class WelfordAccumulatorState:
    metric_name: str
    count: int
    mean: float
    m2: float
    variance: float
    std_dev: float
    min_value: float | None
    max_value: float | None
    status_flag: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric_name": self.metric_name,
            "count": self.count,
            "mean": round(self.mean, 8),
            "m2": round(self.m2, 10),
            "variance": round(self.variance, 10),
            "std_dev": round(self.std_dev, 8),
            "min_value": self.min_value,
            "max_value": self.max_value,
            "status_flag": self.status_flag,
        }


@dataclass(frozen=True)
class SrmChiSquareResult:
    experiment_id: str
    total_observations: int
    degrees_of_freedom: int
    chi2_stat: float
    p_value: float
    alpha: float
    srm_detected: bool
    max_relative_skew: float
    expected_counts: dict[str, float]
    observed_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "total_observations": self.total_observations,
            "degrees_of_freedom": self.degrees_of_freedom,
            "chi2_stat": round(self.chi2_stat, 6),
            "p_value": round(self.p_value, 8),
            "alpha": self.alpha,
            "srm_detected": self.srm_detected,
            "max_relative_skew": round(self.max_relative_skew, 6),
            "expected_counts": {k: round(v, 3) for k, v in self.expected_counts.items()},
            "observed_counts": dict(self.observed_counts),
        }


@dataclass(frozen=True)
class RateDriftAlert:
    metric_name: str
    observed_value: float
    baseline_mean: float
    baseline_std: float
    z_score: float
    status_flag: str
    drifted: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric_name": self.metric_name,
            "observed_value": round(self.observed_value, 6),
            "baseline_mean": round(self.baseline_mean, 6),
            "baseline_std": round(self.baseline_std, 6),
            "z_score": round(self.z_score, 6),
            "status_flag": self.status_flag,
            "drifted": self.drifted,
        }


@dataclass(frozen=True)
class WatchdogBatchDiagnosis:
    batch_id: str
    experiment_id: str
    srm_result: SrmChiSquareResult
    crack_stats: WelfordAccumulatorState
    peel_stats: WelfordAccumulatorState
    crack_drift: RateDriftAlert
    peel_drift: RateDriftAlert

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "experiment_id": self.experiment_id,
            "srm_result": self.srm_result.to_dict(),
            "crack_stats": self.crack_stats.to_dict(),
            "peel_stats": self.peel_stats.to_dict(),
            "crack_drift": self.crack_drift.to_dict(),
            "peel_drift": self.peel_drift.to_dict(),
        }
