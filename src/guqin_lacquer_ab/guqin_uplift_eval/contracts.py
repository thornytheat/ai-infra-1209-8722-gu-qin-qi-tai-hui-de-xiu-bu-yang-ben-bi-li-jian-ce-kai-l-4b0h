from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class UpliftEvaluationError(ValueError):
    """Raised when logits or OOD configuration parameters are invalid."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


@dataclass(frozen=True)
class ArtisanPolicyProfile:
    artisan_id: str
    display_name: str
    wood_specialty: tuple[str, ...]
    ash_specialty: tuple[str, ...]
    target_rh_pct: float
    recommended_coats: int
    historical_crack_rate: float
    base_logit: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArtisanPolicyProfile:
        return cls(
            artisan_id=str(data["artisan_id"]),
            display_name=str(data.get("display_name", data["artisan_id"])),
            wood_specialty=tuple(str(w) for w in data.get("wood_specialty", ())),
            ash_specialty=tuple(str(a) for a in data.get("ash_specialty", ())),
            target_rh_pct=float(data.get("target_rh_pct", 72.0)),
            recommended_coats=int(data.get("recommended_coats", 4)),
            historical_crack_rate=float(data.get("historical_crack_rate", 0.015)),
            base_logit=float(data.get("base_logit", 0.0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "artisan_id": self.artisan_id,
            "display_name": self.display_name,
            "wood_specialty": list(self.wood_specialty),
            "ash_specialty": list(self.ash_specialty),
            "target_rh_pct": self.target_rh_pct,
            "recommended_coats": self.recommended_coats,
            "historical_crack_rate": self.historical_crack_rate,
            "base_logit": self.base_logit,
        }


@dataclass(frozen=True)
class OodThresholds:
    temperature: float = 1.0
    max_free_energy: float = -2.0
    min_humidity_rh: float = 35.0
    max_humidity_rh: float = 90.0
    min_coats: int = 1
    max_coats: int = 16

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OodThresholds:
        temp = float(data.get("temperature", 1.0))
        if temp <= 0.0:
            raise UpliftEvaluationError("INVALID_TEMPERATURE", f"Temperature must be > 0, got {temp}")
        return cls(
            temperature=temp,
            max_free_energy=float(data.get("max_free_energy", -2.0)),
            min_humidity_rh=float(data.get("min_humidity_rh", 35.0)),
            max_humidity_rh=float(data.get("max_humidity_rh", 90.0)),
            min_coats=int(data.get("min_coats", 1)),
            max_coats=int(data.get("max_coats", 16)),
        )


@dataclass(frozen=True)
class UpliftScoringVerdict:
    recommended_artisan_id: str
    probabilities: dict[str, float]
    logsumexp_value: float
    free_energy: float
    temperature: float
    ood_rejected: bool
    ood_reasons: tuple[str, ...] = field(default_factory=tuple)
    expected_uplift_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "recommended_artisan_id": self.recommended_artisan_id,
            "probabilities": {k: round(v, 8) for k, v in self.probabilities.items()},
            "logsumexp_value": round(self.logsumexp_value, 8),
            "free_energy": round(self.free_energy, 8),
            "temperature": self.temperature,
            "ood_rejected": self.ood_rejected,
            "ood_reasons": list(self.ood_reasons),
            "expected_uplift_score": round(self.expected_uplift_score, 6),
        }
