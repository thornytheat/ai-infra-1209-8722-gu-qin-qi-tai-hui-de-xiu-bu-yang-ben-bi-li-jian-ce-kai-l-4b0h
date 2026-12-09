from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

from ..crackle_srm_watchdog.contracts import SrmChiSquareResult
from ..peel_fault_breaker.contracts import parse_strict_utc

HALT_STATE_EXECUTE = "EXECUTE_HALT"
HALT_STATE_HALTED = "HALTED"
HALT_STATE_DEFER = "DEFER_PENDING_REPORTS"
HALT_STATE_INSUFFICIENT = "INSUFFICIENT_SAMPLES"
HALT_STATE_RUNNING = "KEEP_RUNNING"

KNOWN_HALT_STATES = frozenset(
    {
        HALT_STATE_EXECUTE,
        HALT_STATE_HALTED,
        HALT_STATE_DEFER,
        HALT_STATE_INSUFFICIENT,
        HALT_STATE_RUNNING,
    }
)


class HaltAdjudicationError(ValueError):
    """Raised when a workshop report, cohort, or halt execution request is malformed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _parse_observations(raw_values: Any, field_name: str) -> tuple[float, ...]:
    if raw_values is None:
        return ()
    if not isinstance(raw_values, (list, tuple)):
        raise HaltAdjudicationError(
            "INVALID_OBSERVATIONS", f"'{field_name}' must be a list of numbers"
        )
    parsed: list[float] = []
    for raw in raw_values:
        if isinstance(raw, bool):
            raise HaltAdjudicationError(
                "INVALID_OBSERVATION", f"'{field_name}' cannot contain booleans"
            )
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise HaltAdjudicationError(
                "INVALID_OBSERVATION", f"'{field_name}' contains a non-numeric value"
            ) from exc
        if not math.isfinite(value):
            raise HaltAdjudicationError(
                "NON_FINITE_OBSERVATION",
                f"'{field_name}' contains non-finite value {raw!r}",
            )
        parsed.append(value)
    return tuple(parsed)


@dataclass(frozen=True)
class HaltPolicySpec:
    """Per-experiment halt policy shared by every reporting workshop.

    ``expected_total_zithers`` is the planned cycle size.  When it is larger than the
    number of zithers already reported, missing workshops are assumed to contribute only
    healthy observations ("benign completion"), so a rate breach is only executable early
    when it survives that most favourable dilution.  ``urgent_breach_multiplier`` removes
    that wait for unmistakably widespread cracking.
    """

    target_arm_ratios: dict[str, float]
    max_crack_rate: float = 0.045
    max_peel_rate: float = 0.030
    srm_alpha: float = 0.001
    min_observations: int = 20
    expected_total_zithers: int | None = None
    urgent_breach_multiplier: float = 2.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HaltPolicySpec:
        if not isinstance(data, dict):
            raise HaltAdjudicationError("INVALID_POLICY", "Halt policy must be a mapping")
        raw_ratios = data.get("target_arm_ratios")
        if not isinstance(raw_ratios, dict) or len(raw_ratios) < 2:
            raise HaltAdjudicationError(
                "INVALID_TARGET_RATIOS", "target_arm_ratios must define at least 2 arms"
            )
        ratios: dict[str, float] = {}
        ratio_sum = 0.0
        for arm_id, raw_ratio in raw_ratios.items():
            clean_arm = str(arm_id).strip()
            if not clean_arm:
                raise HaltAdjudicationError("EMPTY_ARM_ID", "Arm id cannot be empty")
            try:
                ratio = float(raw_ratio)
            except (TypeError, ValueError) as exc:
                raise HaltAdjudicationError(
                    "INVALID_TARGET_RATIO", f"Target ratio for arm '{clean_arm}' is not numeric"
                ) from exc
            if not math.isfinite(ratio) or ratio <= 0.0:
                raise HaltAdjudicationError(
                    "NON_POSITIVE_TARGET_RATIO",
                    f"Target ratio for arm '{clean_arm}' must be finite and > 0",
                )
            ratios[clean_arm] = ratio
            ratio_sum += ratio
        if ratio_sum <= 0.0:
            raise HaltAdjudicationError("INVALID_TARGET_RATIOS", "Target ratios sum must be > 0")
        normalized = {arm: ratio / ratio_sum for arm, ratio in ratios.items()}

        max_crack_rate = float(data.get("max_crack_rate", 0.045))
        max_peel_rate = float(data.get("max_peel_rate", 0.030))
        if not math.isfinite(max_crack_rate) or max_crack_rate <= 0.0:
            raise HaltAdjudicationError("INVALID_MAX_CRACK_RATE", "max_crack_rate must be > 0")
        if not math.isfinite(max_peel_rate) or max_peel_rate <= 0.0:
            raise HaltAdjudicationError("INVALID_MAX_PEEL_RATE", "max_peel_rate must be > 0")

        srm_alpha = float(data.get("srm_alpha", 0.001))
        if not (0.0 < srm_alpha < 1.0):
            raise HaltAdjudicationError("INVALID_SRM_ALPHA", "srm_alpha must be in (0, 1)")

        min_observations = int(data.get("min_observations", 20))
        if min_observations < 0:
            raise HaltAdjudicationError(
                "INVALID_MIN_OBSERVATIONS", "min_observations cannot be negative"
            )

        raw_expected = data.get("expected_total_zithers")
        expected = None if raw_expected is None else int(raw_expected)
        if expected is not None and expected < 0:
            raise HaltAdjudicationError(
                "INVALID_EXPECTED_TOTAL", "expected_total_zithers cannot be negative"
            )

        urgent = float(data.get("urgent_breach_multiplier", 2.0))
        if not math.isfinite(urgent) or urgent <= 1.0:
            raise HaltAdjudicationError(
                "INVALID_URGENT_MULTIPLIER", "urgent_breach_multiplier must be > 1"
            )

        return cls(
            target_arm_ratios=normalized,
            max_crack_rate=max_crack_rate,
            max_peel_rate=max_peel_rate,
            srm_alpha=srm_alpha,
            min_observations=min_observations,
            expected_total_zithers=expected,
            urgent_breach_multiplier=urgent,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_arm_ratios": dict(self.target_arm_ratios),
            "max_crack_rate": self.max_crack_rate,
            "max_peel_rate": self.max_peel_rate,
            "srm_alpha": self.srm_alpha,
            "min_observations": self.min_observations,
            "expected_total_zithers": self.expected_total_zithers,
            "urgent_breach_multiplier": self.urgent_breach_multiplier,
        }


@dataclass(frozen=True)
class ExperimentCohortSpec:
    """Roster of workshops expected to report for one experiment cycle."""

    experiment_id: str
    workshops: tuple[str, ...]
    policy: HaltPolicySpec

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExperimentCohortSpec:
        if not isinstance(data, dict):
            raise HaltAdjudicationError("INVALID_COHORT", "Cohort must be a mapping")
        experiment_id = str(data.get("experiment_id", "")).strip()
        if not experiment_id:
            raise HaltAdjudicationError("EMPTY_EXPERIMENT_ID", "experiment_id cannot be empty")
        raw_workshops = data.get("workshops")
        if not isinstance(raw_workshops, (list, tuple)) or not raw_workshops:
            raise HaltAdjudicationError(
                "EMPTY_WORKSHOP_ROSTER", "workshops roster must be a non-empty list"
            )
        workshops: list[str] = []
        for raw in raw_workshops:
            name = str(raw).strip()
            if not name:
                raise HaltAdjudicationError("EMPTY_WORKSHOP_ID", "Workshop id cannot be empty")
            if name in workshops:
                raise HaltAdjudicationError(
                    "DUPLICATE_WORKSHOP_ID", f"Duplicate workshop '{name}' in roster"
                )
            workshops.append(name)
        policy_raw = data.get("policy")
        if not isinstance(policy_raw, dict):
            raise HaltAdjudicationError(
                "MISSING_HALT_POLICY", f"Cohort '{experiment_id}' requires a policy object"
            )
        return cls(
            experiment_id=experiment_id,
            workshops=tuple(workshops),
            policy=HaltPolicySpec.from_dict(policy_raw),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "workshops": list(self.workshops),
            "policy": self.policy.to_dict(),
        }


@dataclass(frozen=True)
class WorkshopReport:
    """One workshop's (possibly supplementary) batch of observations."""

    report_id: str
    idempotency_key: str
    experiment_id: str
    workshop_id: str
    timestamp_utc: str
    observed_arm_counts: dict[str, int]
    crack_observations: tuple[float, ...] = ()
    peel_observations: tuple[float, ...] = ()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkshopReport:
        if not isinstance(data, dict):
            raise HaltAdjudicationError("INVALID_REPORT", "Workshop report must be a mapping")
        report_id = str(data.get("report_id", "")).strip()
        idempotency_key = str(data.get("idempotency_key", "")).strip()
        experiment_id = str(data.get("experiment_id", "")).strip()
        workshop_id = str(data.get("workshop_id", "")).strip()
        for field_name, value in (
            ("report_id", report_id),
            ("idempotency_key", idempotency_key),
            ("experiment_id", experiment_id),
            ("workshop_id", workshop_id),
        ):
            if not value:
                raise HaltAdjudicationError(
                    "EMPTY_REPORT_FIELD", f"Field '{field_name}' cannot be empty"
                )

        raw_ts = str(data.get("timestamp_utc", "")).strip()
        if not raw_ts:
            raise HaltAdjudicationError("EMPTY_UTC_TIMESTAMP", "timestamp_utc cannot be empty")
        try:
            dt = parse_strict_utc(raw_ts)
        except ValueError as exc:
            raise HaltAdjudicationError("INVALID_UTC_TIMESTAMP", str(exc)) from exc
        canonical_ts = dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        raw_counts = data.get("observed_arm_counts")
        if not isinstance(raw_counts, dict) or not raw_counts:
            raise HaltAdjudicationError(
                "EMPTY_ARM_COUNTS", "observed_arm_counts must be a non-empty mapping"
            )
        counts: dict[str, int] = {}
        for arm_id, raw_count in raw_counts.items():
            clean_arm = str(arm_id).strip()
            if not clean_arm:
                raise HaltAdjudicationError("EMPTY_ARM_ID", "Arm id cannot be empty")
            if isinstance(raw_count, bool):
                raise HaltAdjudicationError(
                    "INVALID_ARM_COUNT", f"Arm '{clean_arm}' count must be an integer"
                )
            try:
                count = int(raw_count)
            except (TypeError, ValueError) as exc:
                raise HaltAdjudicationError(
                    "INVALID_ARM_COUNT", f"Arm '{clean_arm}' count is not an integer"
                ) from exc
            if count < 0:
                raise HaltAdjudicationError(
                    "NEGATIVE_ARM_COUNT", f"Arm '{clean_arm}' count cannot be negative"
                )
            counts[clean_arm] = count
        if sum(counts.values()) <= 0:
            raise HaltAdjudicationError(
                "EMPTY_ARM_COUNTS", "observed_arm_counts must contain at least one observation"
            )

        return cls(
            report_id=report_id,
            idempotency_key=idempotency_key,
            experiment_id=experiment_id,
            workshop_id=workshop_id,
            timestamp_utc=canonical_ts,
            observed_arm_counts=counts,
            crack_observations=_parse_observations(
                data.get("crack_observations"), "crack_observations"
            ),
            peel_observations=_parse_observations(
                data.get("peel_observations"), "peel_observations"
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id,
            "idempotency_key": self.idempotency_key,
            "experiment_id": self.experiment_id,
            "workshop_id": self.workshop_id,
            "timestamp_utc": self.timestamp_utc,
            "observed_arm_counts": dict(self.observed_arm_counts),
            "crack_observations": list(self.crack_observations),
            "peel_observations": list(self.peel_observations),
        }


@dataclass(frozen=True)
class MergedSampleStats:
    """Order-independent aggregate of many reports/dockets."""

    total_zithers: int
    observed_arm_counts: dict[str, int]
    crack_count: int
    crack_mean: float | None
    crack_variance: float | None
    peel_count: int
    peel_mean: float | None
    peel_variance: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_zithers": self.total_zithers,
            "observed_arm_counts": dict(self.observed_arm_counts),
            "crack_count": self.crack_count,
            "crack_mean": None if self.crack_mean is None else round(self.crack_mean, 8),
            "crack_variance": (
                None if self.crack_variance is None else round(self.crack_variance, 10)
            ),
            "peel_count": self.peel_count,
            "peel_mean": None if self.peel_mean is None else round(self.peel_mean, 8),
            "peel_variance": (
                None if self.peel_variance is None else round(self.peel_variance, 10)
            ),
        }


@dataclass(frozen=True)
class HaltVerdict:
    """Reviewable adjudication of whether one experiment may be halted now."""

    experiment_id: str
    state: str
    executable_now: bool
    executed: bool
    warrant_halt: bool
    restored: bool
    halt_reasons: tuple[str, ...]
    defer_reasons: tuple[str, ...]
    pending_workshops: tuple[str, ...]
    reported_workshops: tuple[str, ...]
    active_report_ids: tuple[str, ...]
    retracted_report_ids: tuple[str, ...]
    stats: MergedSampleStats
    srm: SrmChiSquareResult
    srm_decisive_after_benign_completion: bool
    benign_total_zithers: int
    benign_crack_rate: float | None
    benign_peel_rate: float | None
    priority_score: float
    adjudication_id: str
    checked_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "state": self.state,
            "executable_now": self.executable_now,
            "executed": self.executed,
            "warrant_halt": self.warrant_halt,
            "restored": self.restored,
            "halt_reasons": list(self.halt_reasons),
            "defer_reasons": list(self.defer_reasons),
            "pending_workshops": list(self.pending_workshops),
            "reported_workshops": list(self.reported_workshops),
            "active_report_ids": list(self.active_report_ids),
            "retracted_report_ids": list(self.retracted_report_ids),
            "stats": self.stats.to_dict(),
            "srm": self.srm.to_dict(),
            "srm_decisive_after_benign_completion": self.srm_decisive_after_benign_completion,
            "benign_total_zithers": self.benign_total_zithers,
            "benign_crack_rate": (
                None if self.benign_crack_rate is None else round(self.benign_crack_rate, 8)
            ),
            "benign_peel_rate": (
                None if self.benign_peel_rate is None else round(self.benign_peel_rate, 8)
            ),
            "priority_score": round(self.priority_score, 6),
            "adjudication_id": self.adjudication_id,
            "checked_at_utc": self.checked_at_utc,
        }


@dataclass(frozen=True)
class ReportSubmissionReceipt:
    applied: bool
    duplicate_ignored: bool
    verdict: HaltVerdict
    audit_seq: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "duplicate_ignored": self.duplicate_ignored,
            "audit_seq": self.audit_seq,
            "verdict": self.verdict.to_dict(),
        }


@dataclass(frozen=True)
class RetractionReceipt:
    report_id: str
    retracted: bool
    restored: bool
    already_retracted: bool
    verdict: HaltVerdict
    audit_seq: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id,
            "retracted": self.retracted,
            "restored": self.restored,
            "already_retracted": self.already_retracted,
            "audit_seq": self.audit_seq,
            "verdict": self.verdict.to_dict(),
        }


@dataclass(frozen=True)
class HaltExecutionReceipt:
    experiment_id: str
    executed: bool
    already_executed: bool
    verdict: HaltVerdict
    audit_seq: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "executed": self.executed,
            "already_executed": self.already_executed,
            "audit_seq": self.audit_seq,
            "verdict": self.verdict.to_dict(),
        }


@dataclass(frozen=True)
class BulkVerificationReport:
    """Result of streaming (bounded-memory) or materialised docket verification."""

    experiment_id: str
    total_dockets: int
    stats: MergedSampleStats
    srm: SrmChiSquareResult | None
    chunk_size: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "total_dockets": self.total_dockets,
            "stats": self.stats.to_dict(),
            "srm": None if self.srm is None else self.srm.to_dict(),
            "chunk_size": self.chunk_size,
        }


def stable_adjudication_id(
    experiment_id: str,
    policy: HaltPolicySpec,
    state: str,
    executed: bool,
    halt_reasons: tuple[str, ...],
    defer_reasons: tuple[str, ...],
    active_reports: list[dict[str, Any]],
    retracted_reports: list[dict[str, Any]],
    stats: MergedSampleStats,
    srm_p_value: float,
) -> str:
    """Deterministic digest of a verdict, stable across arrival order of reports."""
    material = canonical_json(
        {
            "experiment_id": experiment_id,
            "policy": policy.to_dict(),
            "state": state,
            "executed": executed,
            "halt_reasons": list(halt_reasons),
            "defer_reasons": list(defer_reasons),
            "active_reports": sorted(active_reports, key=lambda item: item["report_id"]),
            "retracted_reports": sorted(
                retracted_reports, key=lambda item: item["report_id"]
            ),
            "stats": stats.to_dict(),
            "srm_p_value": round(float(srm_p_value), 12),
        }
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
