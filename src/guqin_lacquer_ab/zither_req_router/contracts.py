from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


VALID_WOODS = frozenset({"paulownia", "fir"})
VALID_ASH_GROUNDS = frozenset({"deer_antler", "ceramic"})

WOOD_ALIASES: dict[str, str] = {
    "paulownia": "paulownia",
    "tong": "paulownia",
    "桐木": "paulownia",
    "老桐": "paulownia",
    "老桐木": "paulownia",
    "泡桐": "paulownia",
    "fir": "fir",
    "shan": "fir",
    "杉木": "fir",
    "古杉": "fir",
    "古杉木": "fir",
    "老杉": "fir",
}

ASH_ALIASES: dict[str, str] = {
    "deer_antler": "deer_antler",
    "antler": "deer_antler",
    "deer-antler": "deer_antler",
    "鹿角霜": "deer_antler",
    "鹿角灰": "deer_antler",
    "鹿角": "deer_antler",
    "ceramic": "ceramic",
    "tile_ash": "ceramic",
    "瓦灰": "ceramic",
    "瓷粉": "ceramic",
    "砖灰": "ceramic",
}


class ZitherRequestValidationError(ValueError):
    """Raised when a guqin restoration routing request violates domain schema."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"[{code}] {message}")


@dataclass(frozen=True)
class RawZitherRestorationInput:
    zither_id: Any
    soundboard_wood: Any
    ash_ground: Any
    curing_humidity_rh: Any
    urushi_coats: Any
    routing_key: Any
    timestamp_utc: Any
    candidate_logits: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RawZitherRestorationInput:
        raw_logits = payload.get("candidate_logits") or {}
        if not isinstance(raw_logits, dict):
            raise ZitherRequestValidationError(
                "INVALID_LOGITS_MAP", "candidate_logits must be a mapping"
            )
        parsed_logits: dict[str, float] = {}
        for k, v in raw_logits.items():
            parsed_logits[str(k)] = float(v)
        return cls(
            zither_id=payload.get("zither_id", ""),
            soundboard_wood=payload.get("soundboard_wood", ""),
            ash_ground=payload.get("ash_ground", ""),
            curing_humidity_rh=payload.get("curing_humidity_rh", 0.0),
            urushi_coats=payload.get("urushi_coats", 0),
            routing_key=payload.get("routing_key", ""),
            timestamp_utc=payload.get("timestamp_utc", ""),
            candidate_logits=parsed_logits,
        )


@dataclass(frozen=True)
class NormalizedZitherRequest:
    zither_id: str
    soundboard_wood: str
    ash_ground: str
    curing_humidity_rh: float
    urushi_coats: int
    routing_key: str
    timestamp_utc: str
    candidate_logits: dict[str, float]
    sanitization_notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "zither_id": self.zither_id,
            "soundboard_wood": self.soundboard_wood,
            "ash_ground": self.ash_ground,
            "curing_humidity_rh": self.curing_humidity_rh,
            "urushi_coats": self.urushi_coats,
            "routing_key": self.routing_key,
            "timestamp_utc": self.timestamp_utc,
            "candidate_logits": dict(self.candidate_logits),
            "sanitization_notes": list(self.sanitization_notes),
        }


@dataclass(frozen=True)
class DeterministicBucketCoord:
    layer_id: str
    layer_salt: str
    routing_key: str
    bucket: int
    modulus: int
    digest_prefix: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer_id": self.layer_id,
            "layer_salt": self.layer_salt,
            "routing_key": self.routing_key,
            "bucket": self.bucket,
            "modulus": self.modulus,
            "digest_prefix": self.digest_prefix,
        }


@dataclass(frozen=True)
class ZitherNormalizationReport:
    accepted_count: int
    rejected_count: int
    sanitized_fields_total: int
    normalized_requests: list[NormalizedZitherRequest]
    errors: list[dict[str, str]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted_count": self.accepted_count,
            "rejected_count": self.rejected_count,
            "sanitized_fields_total": self.sanitized_fields_total,
            "normalized_requests": [req.to_dict() for req in self.normalized_requests],
            "errors": list(self.errors),
        }
