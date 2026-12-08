from __future__ import annotations

import unittest

from guqin_lacquer_ab.zither_req_router import (
    ZitherRequestRouterService,
    ZitherRequestValidationError,
)


class TestZitherReqRouter(unittest.TestCase):
    def setUp(self) -> None:
        self.router = ZitherRequestRouterService()

    def test_sanitizes_bom_zero_width_emoji_and_fullwidth_units(self) -> None:
        raw = {
            "zither_id": "\ufeffQIN-\u200bDIRTY-００１🪵",
            "soundboard_wood": "老桐木\u200c",
            "ash_ground": "鹿角霜\u200b",
            "curing_humidity_rh": "７４．５％",
            "urushi_coats": "５道",
            "routing_key": "\ufeffkey_\u200b００１",
            "timestamp_utc": "2026-06-15T16:30:00+08:00",
            "candidate_logits": {"ART_SHEN": 4.5},
        }
        norm = self.router.normalize_request(raw)
        self.assertEqual(norm.zither_id, "QIN-DIRTY-001")
        self.assertEqual(norm.soundboard_wood, "paulownia")
        self.assertEqual(norm.ash_ground, "deer_antler")
        self.assertAlmostEqual(norm.curing_humidity_rh, 74.5, places=2)
        self.assertEqual(norm.urushi_coats, 5)
        self.assertEqual(norm.routing_key, "key_001")
        self.assertEqual(norm.timestamp_utc, "2026-06-15T08:30:00Z")
        self.assertGreaterEqual(len(norm.sanitization_notes), 6)

    def test_rejects_unsupported_wood_and_ash_ground(self) -> None:
        with self.assertRaises(ZitherRequestValidationError) as ctx_wood:
            self.router.normalize_wood("bamboo_ply")
        self.assertEqual(ctx_wood.exception.code, "UNSUPPORTED_SOUNDBOARD_WOOD")

        with self.assertRaises(ZitherRequestValidationError) as ctx_ash:
            self.router.normalize_ash_ground("synthetic_epoxy")
        self.assertEqual(ctx_ash.exception.code, "UNSUPPORTED_ASH_GROUND")

    def test_rejects_naive_timestamp_without_timezone(self) -> None:
        with self.assertRaises(ZitherRequestValidationError) as ctx:
            self.router.normalize_utc_timestamp("2026-06-15T12:00:00")
        self.assertEqual(ctx.exception.code, "NAIVE_TIMESTAMP_FORBIDDEN")

    def test_rejects_out_of_domain_humidity_and_coats(self) -> None:
        with self.assertRaises(ZitherRequestValidationError) as ctx_rh:
            self.router.parse_humidity_rh("105.0%")
        self.assertEqual(ctx_rh.exception.code, "HUMIDITY_OUT_OF_DOMAIN")

        with self.assertRaises(ZitherRequestValidationError) as ctx_coats:
            self.router.parse_urushi_coats("32道")
        self.assertEqual(ctx_coats.exception.code, "COATS_OUT_OF_DOMAIN")

    def test_deterministic_orthogonal_layer_bucketing(self) -> None:
        salts = {
            "ash_ground_layer": "salt_ash_a",
            "curing_humidity_layer": "salt_rh_b",
            "urushi_coat_layer": "salt_coat_c",
        }
        first = self.router.compute_orthogonal_coords("qin_key_42", salts, modulus=1000)
        second = self.router.compute_orthogonal_coords("qin_key_42", salts, modulus=1000)
        self.assertEqual(first["ash_ground_layer"].bucket, second["ash_ground_layer"].bucket)
        self.assertEqual(
            first["curing_humidity_layer"].bucket,
            second["curing_humidity_layer"].bucket,
        )
        for coord in first.values():
            self.assertGreaterEqual(coord.bucket, 0)
            self.assertLess(coord.bucket, 1000)

    def test_batch_normalization_collects_valid_and_invalid_items(self) -> None:
        report = self.router.normalize_batch(
            [
                {
                    "zither_id": "QIN-1",
                    "soundboard_wood": "fir",
                    "ash_ground": "ceramic",
                    "curing_humidity_rh": 70.0,
                    "urushi_coats": 4,
                    "routing_key": "rk_1",
                    "timestamp_utc": "2026-06-15T08:00:00Z",
                },
                {
                    "zither_id": "\u200b",
                    "soundboard_wood": "fir",
                    "ash_ground": "ceramic",
                    "curing_humidity_rh": 70.0,
                    "urushi_coats": 4,
                    "routing_key": "rk_2",
                    "timestamp_utc": "2026-06-15T08:00:00Z",
                },
            ]
        )
        self.assertEqual(report.accepted_count, 1)
        self.assertEqual(report.rejected_count, 1)
        self.assertEqual(report.errors[0]["code"], "EMPTY_IDENTIFIER")


if __name__ == "__main__":
    unittest.main()
