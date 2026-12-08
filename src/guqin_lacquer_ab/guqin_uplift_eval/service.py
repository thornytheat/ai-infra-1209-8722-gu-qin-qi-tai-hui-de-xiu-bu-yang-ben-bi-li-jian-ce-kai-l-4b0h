from __future__ import annotations

import math
from typing import Any

from .contracts import (
    ArtisanPolicyProfile,
    OodThresholds,
    UpliftEvaluationError,
    UpliftScoringVerdict,
)


def _validate_logits(logits: list[float], temperature: float) -> list[float]:
    if not logits:
        raise UpliftEvaluationError("EMPTY_LOGITS", "Cannot compute LogSumExp over empty logits")
    if temperature <= 0.0 or not math.isfinite(temperature):
        raise UpliftEvaluationError("INVALID_TEMPERATURE", f"Invalid temperature {temperature}")
    scaled: list[float] = []
    for val in logits:
        fval = float(val)
        if not math.isfinite(fval):
            raise UpliftEvaluationError("NON_FINITE_LOGIT", f"Logit {val} is not finite")
        scaled.append(fval / temperature)
    return scaled


def shifted_logsumexp(logits: list[float], temperature: float = 1.0) -> float:
    """Numerically stable shifted LogSumExp safe for extreme ±500 logits."""
    scaled = _validate_logits(logits, temperature)
    max_scaled = max(scaled)
    acc = sum(math.exp(val - max_scaled) for val in scaled)
    return max_scaled + math.log(acc)


def shifted_softmax(logits: list[float], temperature: float = 1.0) -> list[float]:
    """Numerically stable shifted Softmax safe for extreme ±500 logits."""
    scaled = _validate_logits(logits, temperature)
    max_scaled = max(scaled)
    exp_vals = [math.exp(val - max_scaled) for val in scaled]
    denom = sum(exp_vals)
    return [ev / denom for ev in exp_vals]


class GuqinUpliftEvalService:
    """Scores restoration artisan uplift with shifted Softmax and Helmholtz free-energy OOD gate."""

    def __init__(self, policy_config: dict[str, Any] | None = None) -> None:
        cfg = policy_config or {}
        baseline_raw = cfg.get("baseline_artisan") or {
            "artisan_id": "TRAD_DEER_ANTLER_BASELINE",
            "display_name": "师承古法鹿角霜三道灰地技师组",
            "wood_specialty": ["paulownia", "fir"],
            "ash_specialty": ["deer_antler", "ceramic"],
            "target_rh_pct": 72.0,
            "recommended_coats": 4,
            "historical_crack_rate": 0.012,
        }
        self._baseline = ArtisanPolicyProfile.from_dict(baseline_raw)
        self._artisans: dict[str, ArtisanPolicyProfile] = {
            self._baseline.artisan_id: self._baseline
        }
        for item in cfg.get("artisans", []):
            profile = ArtisanPolicyProfile.from_dict(item)
            self._artisans[profile.artisan_id] = profile
        self._thresholds = OodThresholds.from_dict(cfg.get("ood_thresholds") or {})

    @property
    def baseline_artisan_id(self) -> str:
        return self._baseline.artisan_id

    @property
    def thresholds(self) -> OodThresholds:
        return self._thresholds

    def default_logits_for_zither(
        self, soundboard_wood: str, ash_ground: str, curing_humidity_rh: float, urushi_coats: int
    ) -> dict[str, float]:
        logits: dict[str, float] = {}
        for aid, profile in self._artisans.items():
            score = profile.base_logit
            if soundboard_wood in profile.wood_specialty:
                score += 1.4
            if ash_ground in profile.ash_specialty:
                score += 1.2
            rh_penalty = abs(curing_humidity_rh - profile.target_rh_pct) * 0.08
            coat_penalty = abs(urushi_coats - profile.recommended_coats) * 0.15
            logits[aid] = round(score - rh_penalty - coat_penalty, 4)
        return logits

    def helmholtz_free_energy(self, logits: list[float], temperature: float | None = None) -> float:
        temp = self._thresholds.temperature if temperature is None else float(temperature)
        lse = shifted_logsumexp(logits, temperature=temp)
        return -temp * lse

    def score_candidates(
        self,
        candidate_logits: dict[str, float],
        curing_humidity_rh: float,
        urushi_coats: int,
        soundboard_wood: str,
        ash_ground: str,
        experiment_boost: float = 0.0,
    ) -> UpliftScoringVerdict:
        if not candidate_logits:
            candidate_logits = self.default_logits_for_zither(
                soundboard_wood=soundboard_wood,
                ash_ground=ash_ground,
                curing_humidity_rh=curing_humidity_rh,
                urushi_coats=urushi_coats,
            )

        ordered_ids = list(candidate_logits.keys())
        raw_values = [float(candidate_logits[aid]) for aid in ordered_ids]
        temp = self._thresholds.temperature
        lse = shifted_logsumexp(raw_values, temperature=temp)
        probs_list = shifted_softmax(raw_values, temperature=temp)
        probs = {aid: prob for aid, prob in zip(ordered_ids, probs_list)}
        free_energy = -temp * lse

        ood_reasons: list[str] = []
        if free_energy > self._thresholds.max_free_energy:
            ood_reasons.append(
                f"HELMHOLTZ_ENERGY_HIGH:{free_energy:.4f}>{self._thresholds.max_free_energy:.4f}"
            )
        if not (self._thresholds.min_humidity_rh <= curing_humidity_rh <= self._thresholds.max_humidity_rh):
            ood_reasons.append(
                f"HUMIDITY_OOD:{curing_humidity_rh}RH_OUTSIDE_[{self._thresholds.min_humidity_rh},{self._thresholds.max_humidity_rh}]"
            )
        if not (self._thresholds.min_coats <= urushi_coats <= self._thresholds.max_coats):
            ood_reasons.append(
                f"COATS_OOD:{urushi_coats}_OUTSIDE_[{self._thresholds.min_coats},{self._thresholds.max_coats}]"
            )

        ood_rejected = bool(ood_reasons)
        if ood_rejected:
            recommended = self._baseline.artisan_id
            uplift_score = 0.0
        else:
            recommended = max(ordered_ids, key=lambda aid: (probs[aid], aid))
            baseline_prob = probs.get(self._baseline.artisan_id, 0.0)
            uplift_score = max(0.0, (probs[recommended] - baseline_prob) * 0.15 + experiment_boost)

        return UpliftScoringVerdict(
            recommended_artisan_id=recommended,
            probabilities=probs,
            logsumexp_value=lse,
            free_energy=free_energy,
            temperature=temp,
            ood_rejected=ood_rejected,
            ood_reasons=tuple(ood_reasons),
            expected_uplift_score=uplift_score,
        )
