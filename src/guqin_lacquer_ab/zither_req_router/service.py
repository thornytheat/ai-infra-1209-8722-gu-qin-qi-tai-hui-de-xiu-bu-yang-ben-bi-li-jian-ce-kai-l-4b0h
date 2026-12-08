from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from .contracts import (
    ASH_ALIASES,
    WOOD_ALIASES,
    DeterministicBucketCoord,
    NormalizedZitherRequest,
    RawZitherRestorationInput,
    ZitherNormalizationReport,
    ZitherRequestValidationError,
)

ZERO_WIDTH_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u200e\u200f\u202a-\u202e\u2060]")
HUMIDITY_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
COAT_INT_RE = re.compile(r"[-+]?\d+")


def _strip_noise_chars(raw_value: Any) -> tuple[str, bool]:
    if raw_value is None:
        return "", False
    original = str(raw_value)
    no_zw = ZERO_WIDTH_RE.sub("", original)
    nfkc = unicodedata.normalize("NFKC", no_zw)
    cleaned_chars: list[str] = []
    for ch in nfkc:
        cat = unicodedata.category(ch)
        if cat in {"So", "Cs", "Co", "Cn"}:
            continue
        if cat == "Cc" and ch not in {" ", "\t"}:
            continue
        cleaned_chars.append(ch)
    cleaned = re.sub(r"\s+", " ", "".join(cleaned_chars)).strip()
    changed = cleaned != original.strip()
    return cleaned, changed


class ZitherRequestRouterService:
    """Parses dirty guqin workshop inputs and assigns deterministic SHA-256 buckets."""

    MIN_HUMIDITY_RH = 20.0
    MAX_HUMIDITY_RH = 98.0
    MIN_COATS = 1
    MAX_COATS = 24

    def clean_identifier(self, raw_value: Any, field_name: str) -> tuple[str, bool]:
        cleaned, changed = _strip_noise_chars(raw_value)
        if not cleaned:
            raise ZitherRequestValidationError(
                "EMPTY_IDENTIFIER", f"Field '{field_name}' cannot be empty after sanitization"
            )
        return cleaned, changed

    def normalize_wood(self, raw_wood: Any) -> tuple[str, bool]:
        cleaned, changed = _strip_noise_chars(raw_wood)
        key = cleaned.lower()
        canonical = WOOD_ALIASES.get(key) or WOOD_ALIASES.get(cleaned)
        if canonical is None:
            raise ZitherRequestValidationError(
                "UNSUPPORTED_SOUNDBOARD_WOOD",
                f"Unsupported soundboard wood '{cleaned}' (expected paulownia or fir)",
            )
        return canonical, changed or (canonical != str(raw_wood))

    def normalize_ash_ground(self, raw_ash: Any) -> tuple[str, bool]:
        cleaned, changed = _strip_noise_chars(raw_ash)
        key = cleaned.lower()
        canonical = ASH_ALIASES.get(key) or ASH_ALIASES.get(cleaned)
        if canonical is None:
            raise ZitherRequestValidationError(
                "UNSUPPORTED_ASH_GROUND",
                f"Unsupported ash-ground material '{cleaned}' (expected deer_antler or ceramic)",
            )
        return canonical, changed or (canonical != str(raw_ash))

    def parse_humidity_rh(self, raw_rh: Any) -> tuple[float, bool]:
        if isinstance(raw_rh, (int, float)) and not isinstance(raw_rh, bool):
            val = float(raw_rh)
            changed = False
        else:
            cleaned, changed = _strip_noise_chars(raw_rh)
            match = HUMIDITY_NUM_RE.search(cleaned)
            if not match:
                raise ZitherRequestValidationError(
                    "INVALID_HUMIDITY_RH", f"Cannot parse curing humidity from '{cleaned}'"
                )
            val = float(match.group(0))
            changed = True
        if not math.isfinite(val) or not (self.MIN_HUMIDITY_RH <= val <= self.MAX_HUMIDITY_RH):
            raise ZitherRequestValidationError(
                "HUMIDITY_OUT_OF_DOMAIN",
                f"Curing humidity {val}%RH outside physical range [{self.MIN_HUMIDITY_RH}, {self.MAX_HUMIDITY_RH}]",
            )
        return round(val, 2), changed

    def parse_urushi_coats(self, raw_coats: Any) -> tuple[int, bool]:
        if isinstance(raw_coats, int) and not isinstance(raw_coats, bool):
            coats = raw_coats
            changed = False
        else:
            cleaned, changed = _strip_noise_chars(raw_coats)
            match = COAT_INT_RE.search(cleaned)
            if not match:
                raise ZitherRequestValidationError(
                    "INVALID_URUSHI_COATS", f"Cannot parse coat count from '{cleaned}'"
                )
            coats = int(match.group(0))
            changed = True
        if not (self.MIN_COATS <= coats <= self.MAX_COATS):
            raise ZitherRequestValidationError(
                "COATS_OUT_OF_DOMAIN",
                f"Urushi coat count {coats} outside physical range [{self.MIN_COATS}, {self.MAX_COATS}]",
            )
        return coats, changed

    def normalize_utc_timestamp(self, raw_ts: Any) -> tuple[str, bool]:
        cleaned, changed = _strip_noise_chars(raw_ts)
        if not cleaned:
            return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), True
        iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        try:
            dt = datetime.fromisoformat(iso_candidate)
        except ValueError as exc:
            raise ZitherRequestValidationError(
                "INVALID_TIMESTAMP", f"Invalid ISO-8601 timestamp '{cleaned}'"
            ) from exc
        if dt.tzinfo is None:
            raise ZitherRequestValidationError(
                "NAIVE_TIMESTAMP_FORBIDDEN",
                f"Timestamp '{cleaned}' must include explicit timezone offset or 'Z'",
            )
        dt_utc = dt.astimezone(timezone.utc)
        canonical = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        return canonical, changed or (canonical != cleaned)

    def normalize_request(
        self, raw_input: RawZitherRestorationInput | dict[str, Any]
    ) -> NormalizedZitherRequest:
        req = (
            raw_input
            if isinstance(raw_input, RawZitherRestorationInput)
            else RawZitherRestorationInput.from_dict(raw_input)
        )
        notes: list[str] = []
        zither_id, z_changed = self.clean_identifier(req.zither_id, "zither_id")
        if z_changed:
            notes.append("sanitized:zither_id")
        wood, w_changed = self.normalize_wood(req.soundboard_wood)
        if w_changed:
            notes.append("canonicalized:soundboard_wood")
        ash, a_changed = self.normalize_ash_ground(req.ash_ground)
        if a_changed:
            notes.append("canonicalized:ash_ground")
        rh, rh_changed = self.parse_humidity_rh(req.curing_humidity_rh)
        if rh_changed:
            notes.append("parsed:curing_humidity_rh")
        coats, c_changed = self.parse_urushi_coats(req.urushi_coats)
        if c_changed:
            notes.append("parsed:urushi_coats")
        routing_key, rk_changed = self.clean_identifier(req.routing_key, "routing_key")
        if rk_changed:
            notes.append("sanitized:routing_key")
        ts_utc, ts_changed = self.normalize_utc_timestamp(req.timestamp_utc)
        if ts_changed:
            notes.append("normalized:timestamp_utc")

        cleaned_logits: dict[str, float] = {}
        for artisan_id, logit in req.candidate_logits.items():
            clean_aid, _ = self.clean_identifier(artisan_id, "artisan_id")
            val = float(logit)
            if not math.isfinite(val):
                raise ZitherRequestValidationError(
                    "NON_FINITE_LOGIT", f"Candidate logit for '{clean_aid}' is not finite"
                )
            cleaned_logits[clean_aid] = val

        return NormalizedZitherRequest(
            zither_id=zither_id,
            soundboard_wood=wood,
            ash_ground=ash,
            curing_humidity_rh=rh,
            urushi_coats=coats,
            routing_key=routing_key,
            timestamp_utc=ts_utc,
            candidate_logits=cleaned_logits,
            sanitization_notes=tuple(notes),
        )

    def compute_layer_bucket(
        self, layer_id: str, layer_salt: str, routing_key: str, modulus: int = 1000
    ) -> DeterministicBucketCoord:
        if modulus <= 0:
            raise ZitherRequestValidationError("INVALID_MODULUS", "Bucket modulus must be positive")
        clean_key, _ = self.clean_identifier(routing_key, "routing_key")
        material = f"{layer_salt}:{clean_key}".encode("utf-8")
        digest = hashlib.sha256(material).digest()
        numeric = int.from_bytes(digest[:8], "big")
        bucket = numeric % modulus
        return DeterministicBucketCoord(
            layer_id=layer_id,
            layer_salt=layer_salt,
            routing_key=clean_key,
            bucket=bucket,
            modulus=modulus,
            digest_prefix=digest.hex()[:12],
        )

    def compute_orthogonal_coords(
        self,
        routing_key: str,
        layer_salts: dict[str, str],
        modulus: int = 1000,
    ) -> dict[str, DeterministicBucketCoord]:
        coords: dict[str, DeterministicBucketCoord] = {}
        for layer_id in sorted(layer_salts):
            coords[layer_id] = self.compute_layer_bucket(
                layer_id=layer_id,
                layer_salt=layer_salts[layer_id],
                routing_key=routing_key,
                modulus=modulus,
            )
        return coords

    def normalize_batch(
        self, raw_items: list[dict[str, Any]]
    ) -> ZitherNormalizationReport:
        accepted: list[NormalizedZitherRequest] = []
        errors: list[dict[str, str]] = []
        sanitized_total = 0
        for idx, item in enumerate(raw_items):
            try:
                norm = self.normalize_request(item)
                sanitized_total += len(norm.sanitization_notes)
                accepted.append(norm)
            except ZitherRequestValidationError as exc:
                errors.append({"index": str(idx), "code": exc.code, "detail": str(exc)})
        return ZitherNormalizationReport(
            accepted_count=len(accepted),
            rejected_count=len(errors),
            sanitized_fields_total=sanitized_total,
            normalized_requests=accepted,
            errors=errors,
        )
