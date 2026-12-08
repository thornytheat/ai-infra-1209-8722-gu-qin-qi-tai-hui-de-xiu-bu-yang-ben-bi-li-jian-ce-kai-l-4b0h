from __future__ import annotations

from typing import Any

from .contracts import (
    BreakerDecisionReceipt,
    BreakerState,
    GuardrailCheckInput,
    GuardrailPolicySpec,
    WindowContractError,
    parse_strict_utc,
)


class PeelFaultBreakerService:
    """UTC half-open window guardrail breaker falling back to traditional deer-antler craft."""

    def __init__(
        self,
        initial_snapshot: dict[str, Any] | None = None,
        config_hash: str = "uninitialized",
        version: int = 0,
    ) -> None:
        self._cached_config_hash: str = config_hash
        self._version: int = version
        self._policy: GuardrailPolicySpec | None = (
            GuardrailPolicySpec.from_snapshot(initial_snapshot)
            if initial_snapshot is not None
            else None
        )
        self._tripped_experiments: dict[str, tuple[str, ...]] = {}
        self._global_tripped: bool = bool(
            initial_snapshot.get("breaker_tripped", False) if initial_snapshot else False
        )
        self._global_trip_reason: str = str(
            initial_snapshot.get("breaker_reason", "") if initial_snapshot else ""
        )
        self._invalidation_count: int = 0
        self._last_invalidated_from: str = ""
        self._decision_cache: dict[tuple[str, str], BreakerDecisionReceipt] = {}

    @property
    def cached_config_hash(self) -> str:
        return self._cached_config_hash

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    @property
    def is_globally_tripped(self) -> bool:
        return self._global_tripped

    def cache_diagnostics(self) -> dict[str, Any]:
        return {
            "cached_config_hash": self._cached_config_hash,
            "version": self._version,
            "global_tripped": self._global_tripped,
            "global_trip_reason": self._global_trip_reason,
            "tripped_experiments": {
                k: list(v) for k, v in self._tripped_experiments.items()
            },
            "invalidation_count": self._invalidation_count,
            "last_invalidated_from": self._last_invalidated_from,
            "cached_decisions": len(self._decision_cache),
        }

    def invalidate_cache(
        self, new_config_hash: str, version: int, snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        self._last_invalidated_from = self._cached_config_hash
        self._decision_cache.clear()
        self._policy = GuardrailPolicySpec.from_snapshot(snapshot)
        self._cached_config_hash = new_config_hash
        self._version = version
        self._global_tripped = bool(snapshot.get("breaker_tripped", False))
        self._global_trip_reason = str(snapshot.get("breaker_reason", ""))
        if not self._global_tripped:
            self._tripped_experiments.clear()
        self._invalidation_count += 1
        return self.cache_diagnostics()

    def _require_policy(self) -> GuardrailPolicySpec:
        if self._policy is None:
            raise WindowContractError(
                "BREAKER_UNINITIALIZED", "Guardrail policy snapshot has not been loaded"
            )
        return self._policy

    def check_observation_window(self, timestamp_utc: str) -> tuple[bool, str]:
        policy = self._require_policy()
        dt = parse_strict_utc(timestamp_utc)
        inside = policy.window.contains(dt)
        return inside, dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def evaluate_guardrail(self, check_input: GuardrailCheckInput) -> BreakerDecisionReceipt:
        policy = self._require_policy()
        in_window, normalized_ts = self.check_observation_window(check_input.timestamp_utc)

        if self._global_tripped:
            reasons = (self._global_trip_reason or "GLOBAL_BREAKER_TRIPPED",)
            receipt = BreakerDecisionReceipt(
                experiment_id=check_input.experiment_id,
                config_hash=self._cached_config_hash,
                state=BreakerState.TRIPPED,
                tripped=True,
                in_observation_window=in_window,
                active_craft_id=policy.baseline_craft_id,
                breach_reasons=reasons,
                checked_at_utc=normalized_ts,
                window_utc=policy.window.to_dict(),
            )
            self._decision_cache[(self._cached_config_hash, check_input.experiment_id)] = receipt
            return receipt

        if not in_window:
            receipt = BreakerDecisionReceipt(
                experiment_id=check_input.experiment_id,
                config_hash=self._cached_config_hash,
                state=BreakerState.OUTSIDE_WINDOW,
                tripped=False,
                in_observation_window=False,
                active_craft_id=policy.baseline_craft_id,
                breach_reasons=("OUTSIDE_UTC_HALF_OPEN_WINDOW",),
                checked_at_utc=normalized_ts,
                window_utc=policy.window.to_dict(),
            )
            self._decision_cache[(self._cached_config_hash, check_input.experiment_id)] = receipt
            return receipt

        if check_input.experiment_id in self._tripped_experiments:
            reasons = self._tripped_experiments[check_input.experiment_id]
            receipt = BreakerDecisionReceipt(
                experiment_id=check_input.experiment_id,
                config_hash=self._cached_config_hash,
                state=BreakerState.TRIPPED,
                tripped=True,
                in_observation_window=True,
                active_craft_id=policy.baseline_craft_id,
                breach_reasons=reasons,
                checked_at_utc=normalized_ts,
                window_utc=policy.window.to_dict(),
            )
            self._decision_cache[(self._cached_config_hash, check_input.experiment_id)] = receipt
            return receipt

        if check_input.total_zithers < policy.min_observations:
            receipt = BreakerDecisionReceipt(
                experiment_id=check_input.experiment_id,
                config_hash=self._cached_config_hash,
                state=BreakerState.CLOSED,
                tripped=False,
                in_observation_window=True,
                active_craft_id=None,
                breach_reasons=(),
                checked_at_utc=normalized_ts,
                window_utc=policy.window.to_dict(),
            )
            self._decision_cache[(self._cached_config_hash, check_input.experiment_id)] = receipt
            return receipt

        breaches: list[str] = []
        if check_input.mean_crack_rate > policy.max_crack_rate:
            breaches.append(
                f"CRACK_RATE_BREACH:{check_input.mean_crack_rate:.4f}>{policy.max_crack_rate:.4f}"
            )
        if check_input.mean_peel_rate > policy.max_peel_rate:
            breaches.append(
                f"PEEL_RATE_BREACH:{check_input.mean_peel_rate:.4f}>{policy.max_peel_rate:.4f}"
            )
        if check_input.srm_detected or check_input.srm_p_value < policy.srm_alpha:
            breaches.append(f"SRM_SKEW_BREACH:p={check_input.srm_p_value:.6f}")

        if breaches:
            reasons_tuple = tuple(breaches)
            self._tripped_experiments[check_input.experiment_id] = reasons_tuple
            receipt = BreakerDecisionReceipt(
                experiment_id=check_input.experiment_id,
                config_hash=self._cached_config_hash,
                state=BreakerState.TRIPPED,
                tripped=True,
                in_observation_window=True,
                active_craft_id=policy.baseline_craft_id,
                breach_reasons=reasons_tuple,
                checked_at_utc=normalized_ts,
                window_utc=policy.window.to_dict(),
            )
        else:
            receipt = BreakerDecisionReceipt(
                experiment_id=check_input.experiment_id,
                config_hash=self._cached_config_hash,
                state=BreakerState.CLOSED,
                tripped=False,
                in_observation_window=True,
                active_craft_id=None,
                breach_reasons=(),
                checked_at_utc=normalized_ts,
                window_utc=policy.window.to_dict(),
            )

        self._decision_cache[(self._cached_config_hash, check_input.experiment_id)] = receipt
        return receipt

    def is_experiment_halted(self, experiment_id: str, timestamp_utc: str) -> tuple[bool, str]:
        policy = self._require_policy()
        in_window, _ = self.check_observation_window(timestamp_utc)
        if self._global_tripped:
            return True, policy.baseline_craft_id
        if not in_window:
            return True, policy.baseline_craft_id
        if experiment_id in self._tripped_experiments:
            return True, policy.baseline_craft_id
        return False, ""
