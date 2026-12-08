from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class WindowContractError(ValueError):
    """Raised when a UTC half-open observation window is malformed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


class BreakerState(str, Enum):
    CLOSED = "CLOSED"
    TRIPPED = "TRIPPED"
    OUTSIDE_WINDOW = "OUTSIDE_WINDOW"


def parse_strict_utc(raw_ts: str) -> datetime:
    text = str(raw_ts).strip()
    if not text:
        raise WindowContractError("EMPTY_UTC_TIMESTAMP", "UTC timestamp cannot be empty")
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise WindowContractError("INVALID_UTC_TIMESTAMP", f"Invalid ISO timestamp '{text}'") from exc
    if dt.tzinfo is None:
        raise WindowContractError(
            "NAIVE_DATETIME_FORBIDDEN", f"Timestamp '{text}' lacks explicit timezone offset"
        )
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class ObservationWindow:
    start_utc: datetime
    end_utc: datetime

    def __post_init__(self) -> None:
        if self.start_utc.tzinfo is None or self.end_utc.tzinfo is None:
            raise WindowContractError("NAIVE_WINDOW_BOUND", "Window bounds must be tz-aware UTC")
        if self.start_utc >= self.end_utc:
            raise WindowContractError(
                "DEGENERATE_WINDOW",
                f"Half-open window requires start_utc < end_utc ({self.start_utc} >= {self.end_utc})",
            )

    @classmethod
    def from_iso(cls, start_iso: str, end_iso: str) -> ObservationWindow:
        return cls(start_utc=parse_strict_utc(start_iso), end_utc=parse_strict_utc(end_iso))

    def contains(self, ts_utc: datetime | str) -> bool:
        dt = parse_strict_utc(ts_utc) if isinstance(ts_utc, str) else ts_utc.astimezone(timezone.utc)
        # Half-open interval [start_utc, end_utc): end_utc is strictly excluded.
        return self.start_utc <= dt < self.end_utc

    def to_dict(self) -> dict[str, str]:
        return {
            "start_utc": self.start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_utc": self.end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }


@dataclass(frozen=True)
class GuardrailPolicySpec:
    baseline_craft_id: str
    window: ObservationWindow
    max_crack_rate: float
    max_peel_rate: float
    srm_alpha: float
    min_observations: int

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, Any]) -> GuardrailPolicySpec:
        policy = snapshot.get("guardrail_policy") or {}
        baseline = str(snapshot.get("baseline_craft_id", "TRAD_DEER_ANTLER_BASELINE"))
        window = ObservationWindow.from_iso(
            str(policy.get("window_start_utc", "2025-01-01T00:00:00Z")),
            str(policy.get("window_end_utc", "2028-12-31T23:59:59Z")),
        )
        return cls(
            baseline_craft_id=baseline,
            window=window,
            max_crack_rate=float(policy.get("max_crack_rate", 0.045)),
            max_peel_rate=float(policy.get("max_peel_rate", 0.030)),
            srm_alpha=float(policy.get("srm_alpha", 0.001)),
            min_observations=int(policy.get("min_observations", 20)),
        )


@dataclass(frozen=True)
class GuardrailCheckInput:
    experiment_id: str
    timestamp_utc: str
    total_zithers: int
    mean_crack_rate: float
    mean_peel_rate: float
    srm_detected: bool = False
    srm_p_value: float = 1.0


@dataclass(frozen=True)
class BreakerDecisionReceipt:
    experiment_id: str
    config_hash: str
    state: BreakerState
    tripped: bool
    in_observation_window: bool
    active_craft_id: str | None
    breach_reasons: tuple[str, ...] = field(default_factory=tuple)
    checked_at_utc: str = ""
    window_utc: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "config_hash": self.config_hash,
            "state": self.state.value,
            "tripped": self.tripped,
            "in_observation_window": self.in_observation_window,
            "active_craft_id": self.active_craft_id,
            "breach_reasons": list(self.breach_reasons),
            "checked_at_utc": self.checked_at_utc,
            "window_utc": dict(self.window_utc),
        }
