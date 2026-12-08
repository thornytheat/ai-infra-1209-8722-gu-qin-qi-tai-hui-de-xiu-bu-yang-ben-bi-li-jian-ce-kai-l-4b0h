from __future__ import annotations

import math
from typing import Iterable

from .contracts import (
    RateDriftAlert,
    SrmChiSquareResult,
    TelemetryInputError,
    WatchdogBatchDiagnosis,
    WelfordAccumulatorState,
)


def _gamma_p_series(a: float, x: float) -> float:
    """Lower regularized incomplete gamma P(a, x) via power series (x < a + 1)."""
    if x <= 0.0:
        return 0.0
    gln = math.lgamma(a)
    ap = a
    term = 1.0 / a
    summation = term
    for _ in range(200):
        ap += 1.0
        term *= x / ap
        summation += term
        if abs(term) < abs(summation) * 1e-14:
            break
    return summation * math.exp(-x + a * math.log(x) - gln)


def _gamma_q_cf(a: float, x: float) -> float:
    """Upper regularized incomplete gamma Q(a, x) via modified Lentz continued fraction."""
    gln = math.lgamma(a)
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / b if abs(b) > tiny else 1.0 / tiny
    h = d
    for i in range(1, 200):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-14:
            break
    return math.exp(-x + a * math.log(x) - gln) * h


def chi2_upper_tail_p(chi2_stat: float, df: int) -> float:
    """Pure-stdlib upper-tail p-value Q(df/2, chi2/2) for Pearson chi-square."""
    if df <= 0:
        raise TelemetryInputError("INVALID_DF", f"Degrees of freedom must be >= 1, got {df}")
    if chi2_stat <= 0.0:
        return 1.0
    a = 0.5 * df
    x = 0.5 * chi2_stat
    if x < a + 1.0:
        return max(0.0, min(1.0, 1.0 - _gamma_p_series(a, x)))
    return max(0.0, min(1.0, _gamma_q_cf(a, x)))


class WelfordTracker:
    """Single-pass numerically stable Welford online mean/variance accumulator."""

    def __init__(self, metric_name: str) -> None:
        self.metric_name = metric_name
        self._count: int = 0
        self._mean: float = 0.0
        self._m2: float = 0.0
        self._min_val: float | None = None
        self._max_val: float | None = None

    def update(self, value: float) -> None:
        val = float(value)
        if not math.isfinite(val):
            raise TelemetryInputError(
                "NON_FINITE_OBSERVATION",
                f"Metric '{self.metric_name}' received non-finite observation {value}",
            )
        self._count += 1
        delta = val - self._mean
        self._mean += delta / self._count
        delta2 = val - self._mean
        self._m2 += delta * delta2
        if self._min_val is None or val < self._min_val:
            self._min_val = val
        if self._max_val is None or val > self._max_val:
            self._max_val = val

    def update_many(self, values: Iterable[float]) -> None:
        for val in values:
            self.update(val)

    def merge(self, other: WelfordTracker) -> WelfordTracker:
        """Chan's parallel Welford merge combining two batch accumulators."""
        if other._count == 0:
            return self
        if self._count == 0:
            self._count = other._count
            self._mean = other._mean
            self._m2 = other._m2
            self._min_val = other._min_val
            self._max_val = other._max_val
            return self
        total = self._count + other._count
        delta = other._mean - self._mean
        new_mean = self._mean + delta * (other._count / total)
        new_m2 = self._m2 + other._m2 + (delta * delta) * (self._count * other._count / total)
        self._count = total
        self._mean = new_mean
        self._m2 = new_m2
        if other._min_val is not None and (self._min_val is None or other._min_val < self._min_val):
            self._min_val = other._min_val
        if other._max_val is not None and (self._max_val is None or other._max_val > self._max_val):
            self._max_val = other._max_val
        return self

    def snapshot(self) -> WelfordAccumulatorState:
        if self._count < 2:
            return WelfordAccumulatorState(
                metric_name=self.metric_name,
                count=self._count,
                mean=self._mean,
                m2=self._m2,
                variance=0.0,
                std_dev=0.0,
                min_value=self._min_val,
                max_value=self._max_val,
                status_flag="INSUFFICIENT_SAMPLES",
            )
        variance = max(0.0, self._m2 / (self._count - 1))
        std_dev = math.sqrt(variance)
        status = "ZERO_VARIANCE" if std_dev < 1e-12 else "OK"
        return WelfordAccumulatorState(
            metric_name=self.metric_name,
            count=self._count,
            mean=self._mean,
            m2=self._m2,
            variance=variance,
            std_dev=std_dev,
            min_value=self._min_val,
            max_value=self._max_val,
            status_flag=status,
        )

    def evaluate_z_score(self, value: float, z_threshold: float = 3.0) -> RateDriftAlert:
        val = float(value)
        if not math.isfinite(val):
            raise TelemetryInputError("NON_FINITE_VALUE", "Observed drift value must be finite")
        snap = self.snapshot()
        if snap.status_flag in {"INSUFFICIENT_SAMPLES", "ZERO_VARIANCE"}:
            return RateDriftAlert(
                metric_name=self.metric_name,
                observed_value=val,
                baseline_mean=snap.mean,
                baseline_std=snap.std_dev,
                z_score=0.0,
                status_flag=snap.status_flag,
                drifted=False,
            )
        z = (val - snap.mean) / snap.std_dev
        return RateDriftAlert(
            metric_name=self.metric_name,
            observed_value=val,
            baseline_mean=snap.mean,
            baseline_std=snap.std_dev,
            z_score=z,
            status_flag="OK",
            drifted=abs(z) >= z_threshold,
        )


class CrackleSrmWatchdogService:
    """Monitors Sample Ratio Mismatch and online lacquer crack/peel variance."""

    def evaluate_srm(
        self,
        experiment_id: str,
        observed_counts: dict[str, int],
        target_ratios: dict[str, float],
        alpha: float = 0.001,
    ) -> SrmChiSquareResult:
        if len(target_ratios) < 2:
            raise TelemetryInputError(
                "SRM_ARM_COUNT_TOO_LOW", "SRM test requires at least 2 experiment arms"
            )
        if not (0.0 < alpha < 1.0):
            raise TelemetryInputError("INVALID_ALPHA", f"SRM alpha must be in (0, 1), got {alpha}")

        ratio_sum = sum(float(v) for v in target_ratios.values())
        if ratio_sum <= 0.0:
            raise TelemetryInputError("INVALID_TARGET_RATIOS", "Target ratios sum must be > 0")

        norm_ratios = {k: float(v) / ratio_sum for k, v in target_ratios.items()}
        for arm_id, ratio in norm_ratios.items():
            if ratio <= 0.0:
                raise TelemetryInputError(
                    "NON_POSITIVE_TARGET_RATIO", f"Target ratio for arm '{arm_id}' must be > 0"
                )

        cleaned_obs: dict[str, int] = {}
        total_n = 0
        for arm_id in norm_ratios:
            cnt = int(observed_counts.get(arm_id, 0))
            if cnt < 0:
                raise TelemetryInputError(
                    "NEGATIVE_OBSERVED_COUNT", f"Arm '{arm_id}' count {cnt} cannot be negative"
                )
            cleaned_obs[arm_id] = cnt
            total_n += cnt

        if total_n <= 0:
            raise TelemetryInputError("EMPTY_SRM_OBSERVATIONS", "Total observed count must be > 0")

        expected_counts: dict[str, float] = {}
        chi2 = 0.0
        max_rel_skew = 0.0
        for arm_id, ratio in norm_ratios.items():
            exp_cnt = total_n * ratio
            expected_counts[arm_id] = exp_cnt
            obs_cnt = cleaned_obs[arm_id]
            diff = obs_cnt - exp_cnt
            chi2 += (diff * diff) / exp_cnt
            rel_skew = abs(diff) / exp_cnt
            if rel_skew > max_rel_skew:
                max_rel_skew = rel_skew

        df = len(norm_ratios) - 1
        p_val = chi2_upper_tail_p(chi2, df)
        return SrmChiSquareResult(
            experiment_id=experiment_id,
            total_observations=total_n,
            degrees_of_freedom=df,
            chi2_stat=chi2,
            p_value=p_val,
            alpha=alpha,
            srm_detected=(p_val < alpha),
            max_relative_skew=max_rel_skew,
            expected_counts=expected_counts,
            observed_counts=cleaned_obs,
        )

    def diagnose_batch(
        self,
        batch_id: str,
        experiment_id: str,
        observed_arm_counts: dict[str, int],
        target_arm_ratios: dict[str, float],
        crack_observations: Iterable[float],
        peel_observations: Iterable[float],
        baseline_crack_tracker: WelfordTracker | None = None,
        baseline_peel_tracker: WelfordTracker | None = None,
        srm_alpha: float = 0.001,
        z_threshold: float = 3.0,
    ) -> WatchdogBatchDiagnosis:
        srm = self.evaluate_srm(
            experiment_id=experiment_id,
            observed_counts=observed_arm_counts,
            target_ratios=target_arm_ratios,
            alpha=srm_alpha,
        )
        crack_tracker = WelfordTracker("crack_rate")
        crack_tracker.update_many(crack_observations)
        crack_snap = crack_tracker.snapshot()

        peel_tracker = WelfordTracker("peel_rate")
        peel_tracker.update_many(peel_observations)
        peel_snap = peel_tracker.snapshot()

        ref_crack = baseline_crack_tracker or crack_tracker
        ref_peel = baseline_peel_tracker or peel_tracker
        crack_drift = ref_crack.evaluate_z_score(crack_snap.mean, z_threshold=z_threshold)
        peel_drift = ref_peel.evaluate_z_score(peel_snap.mean, z_threshold=z_threshold)

        return WatchdogBatchDiagnosis(
            batch_id=batch_id,
            experiment_id=experiment_id,
            srm_result=srm,
            crack_stats=crack_snap,
            peel_stats=peel_snap,
            crack_drift=crack_drift,
            peel_drift=peel_drift,
        )
