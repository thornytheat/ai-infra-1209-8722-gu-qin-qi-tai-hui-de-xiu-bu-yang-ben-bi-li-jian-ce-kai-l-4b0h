from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

from guqin_lacquer_ab.cli import main as cli_main
from guqin_lacquer_ab.dispatcher import GuqinLacquerDispatcher
from guqin_lacquer_ab.server import create_server


REPO_ROOT = Path(__file__).resolve().parents[1]


class TestEndToEnd(unittest.TestCase):
    def test_full_dispatch_guardrail_trip_and_rollback_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            disp = GuqinLacquerDispatcher(
                db_path=Path(tmp_dir) / "registry.sqlite",
                config_dir=REPO_ROOT / "configs",
            )
            try:
                healthy_req = {
                    "zither_id": "QIN-E2E-001",
                    "soundboard_wood": "paulownia",
                    "ash_ground": "deer_antler",
                    "curing_humidity_rh": 73.0,
                    "urushi_coats": 5,
                    "routing_key": "qin_e2e_alpha",
                    "timestamp_utc": "2026-06-15T08:00:00Z",
                    "candidate_logits": {
                        "ART_SHEN_ANTLER": 5.6,
                        "TRAD_DEER_ANTLER_BASELINE": 1.2,
                    },
                }
                v1_res = disp.dispatch_request(healthy_req)
                self.assertFalse(v1_res["breaker_fallback"])
                self.assertEqual(v1_res["final_artisan_id"], "ART_SHEN_ANTLER")

                breach_res = disp.check_guardrail(
                    {
                        "batch_id": "e2e_surge",
                        "experiment_id": "exp_antler_graded_sieve",
                        "timestamp_utc": "2026-06-15T10:00:00Z",
                        "observed_arm_counts": {"control": 190, "treatment_graded": 60},
                        "target_arm_ratios": {"control": 0.5, "treatment_graded": 0.5},
                        "crack_observations": [0.08, 0.09, 0.075],
                        "peel_observations": [0.04, 0.05, 0.045],
                        "total_zithers": 250,
                    },
                    auto_trip_registry=True,
                )
                self.assertTrue(breach_res["breaker_receipt"]["tripped"])
                self.assertEqual(breach_res["registry_trip"]["version"], 2)

                post_trip = disp.dispatch_request(healthy_req)
                self.assertTrue(post_trip["breaker_fallback"])
                self.assertEqual(post_trip["final_artisan_id"], "TRAD_DEER_ANTLER_BASELINE")

                rb = disp.rollback_experiment_suite(expected_version=2, target_version=1)
                self.assertEqual(rb["version"], 3)
                self.assertFalse(rb["breaker_tripped"])
                post_rb = disp.dispatch_request(healthy_req)
                self.assertFalse(post_rb["breaker_fallback"])
                self.assertEqual(post_rb["final_artisan_id"], "ART_SHEN_ANTLER")
                self.assertTrue(disp.ledger.verify_chain().valid)
            finally:
                disp.close()

    def test_cross_module_config_hash_propagation_via_dispatcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            disp = GuqinLacquerDispatcher(
                db_path=Path(tmp_dir) / "registry.sqlite",
                config_dir=REPO_ROOT / "configs",
            )
            try:
                overview_before = disp.experiments_overview()
                h1 = overview_before["active"]["config_hash"]
                self.assertEqual(
                    overview_before["downstream_caches"]["urushi_ortho_matrix"]["cached_config_hash"],
                    h1,
                )
                self.assertEqual(
                    overview_before["downstream_caches"]["peel_fault_breaker"]["cached_config_hash"],
                    h1,
                )
                self.assertEqual(
                    overview_before["downstream_caches"]["guqin_ab_ledger"]["cached_config_hash"],
                    h1,
                )

                updated = json.loads(json.dumps(disp.seed_snapshot))
                updated["experiments"][0]["bucket_end"] = 750
                pub = disp.publish_experiment_suite(expected_version=1, new_snapshot=updated)
                h2 = pub["config_hash"]
                self.assertNotEqual(h1, h2)

                overview_after = disp.experiments_overview()
                for mod_name in ("urushi_ortho_matrix", "peel_fault_breaker", "guqin_ab_ledger"):
                    self.assertEqual(
                        overview_after["downstream_caches"][mod_name]["cached_config_hash"],
                        h2,
                    )
            finally:
                disp.close()

    def test_cli_demo_exits_zero_and_emits_valid_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--config-dir", str(REPO_ROOT / "configs"), "demo"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "demo")
        self.assertTrue(payload["ledger_chain"]["valid"])
        self.assertTrue(payload["exported_file_exists"])

    def test_cli_degraded_handles_dirty_samples_and_readonly_fallback(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--config-dir", str(REPO_ROOT / "configs"), "degraded"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["mode"], "degraded")
        self.assertEqual(
            payload["readonly_fallback_check"]["storage_mode"], "readonly_fallback"
        )
        self.assertTrue(payload["readonly_fallback_check"]["write_rejected_cleanly"])
        self.assertEqual(
            payload["post_trip_fallback_dispatch"]["final_artisan_id"],
            "TRAD_DEER_ANTLER_BASELINE",
        )
        self.assertGreaterEqual(
            payload["degenerate_probe_report"]["degenerate_slices"], 3
        )

    def test_http_server_roundtrip_all_endpoints_and_optimistic_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            httpd, disp = create_server(
                host="127.0.0.1",
                port=0,
                db_path=str(Path(tmp_dir) / "http_registry.sqlite"),
                config_dir=str(REPO_ROOT / "configs"),
            )
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                def req_json(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
                    data = None if body is None else json.dumps(body).encode("utf-8")
                    req = urllib.request.Request(
                        f"{base}{path}",
                        data=data,
                        method=method,
                        headers={"Content-Type": "application/json"} if data else {},
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as err:
                        return err.code, json.loads(err.read().decode("utf-8"))

                st, health = req_json("GET", "/healthz")
                self.assertEqual(st, 200)
                self.assertEqual(health["status"], "ok")

                st, routes = req_json("GET", "/routes")
                self.assertEqual(st, 200)
                self.assertGreaterEqual(len(routes["routes"]), 9)

                st, exps = req_json("GET", "/api/guqin/experiments")
                self.assertEqual(st, 200)
                self.assertEqual(exps["active"]["version"], 1)

                st, dispatch_res = req_json(
                    "POST",
                    "/api/guqin/dispatch",
                    {
                        "zither_id": "\ufeffQIN-HTTP-１",
                        "soundboard_wood": "老桐木",
                        "ash_ground": "鹿角霜",
                        "curing_humidity_rh": "72.5%",
                        "urushi_coats": "5道",
                        "routing_key": "http_key_01",
                        "timestamp_utc": "2026-06-15T08:00:00Z",
                        "candidate_logits": {
                            "ART_SHEN_ANTLER": 500.0,
                            "TRAD_DEER_ANTLER_BASELINE": -500.0,
                        },
                    },
                )
                self.assertEqual(st, 200)
                self.assertEqual(dispatch_res["final_artisan_id"], "ART_SHEN_ANTLER")

                updated_snap = json.loads(json.dumps(disp.seed_snapshot))
                updated_snap["experiments"][0]["bucket_end"] = 700
                st, pub = req_json(
                    "POST",
                    "/api/guqin/experiments/publish",
                    {"expected_version": 1, "snapshot": updated_snap},
                )
                self.assertEqual(st, 200)
                self.assertEqual(pub["version"], 2)

                st_conflict, err_body = req_json(
                    "POST",
                    "/api/guqin/experiments/publish",
                    {"expected_version": 1, "snapshot": updated_snap},
                )
                self.assertEqual(st_conflict, 409)
                self.assertEqual(err_body["error"], "OPTIMISTIC_LOCK_CONFLICT")

                st, guard = req_json(
                    "POST",
                    "/api/guqin/guardrail/check",
                    {
                        "batch_id": "http_b1",
                        "experiment_id": "exp_antler_graded_sieve",
                        "timestamp_utc": "2026-06-15T11:00:00Z",
                        "observed_arm_counts": {"control": 120, "treatment_graded": 120},
                        "target_arm_ratios": {"control": 0.5, "treatment_graded": 0.5},
                        "crack_observations": [0.012, 0.014, 0.011],
                        "peel_observations": [0.005, 0.004, 0.006],
                        "total_zithers": 240,
                    },
                )
                self.assertEqual(st, 200)
                self.assertFalse(guard["breaker_receipt"]["tripped"])

                st, rb = req_json(
                    "POST",
                    "/api/guqin/experiments/rollback",
                    {"expected_version": 2, "target_version": 1},
                )
                self.assertEqual(st, 200)
                self.assertEqual(rb["version"], 3)

                st, ledger_doc = req_json("GET", "/api/guqin/ledger")
                self.assertEqual(st, 200)
                self.assertTrue(ledger_doc["chain_verification"]["valid"])

                st, probe_res = req_json(
                    "POST",
                    "/api/guqin/probe",
                    {
                        "k": 3,
                        "slices": [
                            {
                                "slice_id": "http_s1",
                                "relevant_artisans": ["ART_SHEN_ANTLER"],
                                "predicted_artisans": ["ART_SHEN_ANTLER"],
                                "outcome_labels": {"ART_SHEN_ANTLER": 1},
                                "uplift_scores": {"ART_SHEN_ANTLER": 0.07},
                            }
                        ],
                    },
                )
                self.assertEqual(st, 200)
                self.assertEqual(probe_res["ok_slices"], 1)
            finally:
                httpd.shutdown()
                httpd.server_close()
                disp.close()

    def test_halt_docket_executes_and_restores_through_dispatcher(self) -> None:
        sample = json.loads(
            (REPO_ROOT / "sample_data" / "halt_docket_sample.json").read_text(encoding="utf-8")
        )
        healthy = {
            "zither_id": "QIN-HALT-001",
            "soundboard_wood": "paulownia",
            "ash_ground": "deer_antler",
            "curing_humidity_rh": 73.0,
            "urushi_coats": 5,
            "routing_key": "qin_e2e_alpha",
            "timestamp_utc": "2026-06-16T08:00:00Z",
            "candidate_logits": {
                "ART_SHEN_ANTLER": 5.6,
                "TRAD_DEER_ANTLER_BASELINE": 1.2,
            },
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            disp = GuqinLacquerDispatcher(
                db_path=Path(tmp_dir) / "halt.sqlite",
                config_dir=REPO_ROOT / "configs",
            )
            try:
                pre = disp.dispatch_request(healthy)
                self.assertFalse(pre["breaker_fallback"])

                # Supplements arrive out of order; a retry applies exactly once.
                first = disp.submit_workshop_report(sample["reports"][0])
                self.assertTrue(first["applied"])
                retry = disp.submit_workshop_report(sample["reports"][0])
                self.assertFalse(retry["applied"])
                self.assertTrue(retry["duplicate_ignored"])
                for item in sample["reports"][1:]:
                    disp.submit_workshop_report(item)

                docket = disp.halt_docket(executable_only=True)
                self.assertEqual(len(docket["entries"]), 1)
                self.assertEqual(
                    docket["entries"][0]["experiment_id"], "exp_antler_graded_sieve"
                )
                self.assertTrue(docket["entries"][0]["executable_now"])

                ex = disp.execute_halt(
                    "exp_antler_graded_sieve", "2026-06-16T06:00:00Z"
                )
                self.assertTrue(ex["executed"])
                self.assertEqual(ex["verdict"]["state"], "HALTED")
                post = disp.dispatch_request(healthy)
                self.assertTrue(post["breaker_fallback"])
                self.assertEqual(post["final_artisan_id"], "TRAD_DEER_ANTLER_BASELINE")
                self.assertTrue(
                    any("HALT_DOCKET_EXECUTED" in r for r in post["halted_reasons"])
                )

                # Retract every still-alerting report -> falsely halted experiment restores.
                for item in sample["reports"]:
                    disp.retract_workshop_report(
                        "exp_antler_graded_sieve", item["report_id"], "2026-06-16T07:00:00Z"
                    )
                self.assertFalse(disp.halt_adjudicator.is_experiment_halted(
                    "exp_antler_graded_sieve"))
                post_rb = disp.dispatch_request(healthy)
                self.assertFalse(post_rb["breaker_fallback"])
                self.assertEqual(post_rb["final_artisan_id"], "ART_SHEN_ANTLER")
                self.assertTrue(disp.ledger.verify_chain().valid)
            finally:
                disp.close()

    def test_halt_docket_endpoints_roundtrip_over_http(self) -> None:
        sample = json.loads(
            (REPO_ROOT / "sample_data" / "halt_docket_sample.json").read_text(encoding="utf-8")
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            httpd, disp = create_server(
                host="127.0.0.1",
                port=0,
                db_path=str(Path(tmp_dir) / "halt_http.sqlite"),
                config_dir=str(REPO_ROOT / "configs"),
            )
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"

            def req_json(method: str, path: str, body: dict | None = None):
                data = None if body is None else json.dumps(body).encode("utf-8")
                req = urllib.request.Request(
                    f"{base}{path}", data=data, method=method,
                    headers={"Content-Type": "application/json"} if data else {},
                )
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode("utf-8"))

            try:
                for item in sample["reports"]:
                    st, res = req_json("POST", "/api/guqin/halt/report", item)
                    self.assertEqual(st, 200)
                    self.assertTrue(res["applied"])

                st, docket = req_json("GET", "/api/guqin/halt/docket?executable_only=1")
                self.assertEqual(st, 200)
                self.assertEqual(len(docket["entries"]), 1)

                st, ex = req_json(
                    "POST",
                    "/api/guqin/halt/execute",
                    {
                        "experiment_id": "exp_antler_graded_sieve",
                        "timestamp_utc": "2026-06-16T06:00:00Z",
                    },
                )
                self.assertEqual(st, 200)
                self.assertTrue(ex["executed"])

                st, streamed = req_json(
                    "POST",
                    "/api/guqin/halt/verify",
                    {
                        "experiment_id": "exp_antler_graded_sieve",
                        "dockets": sample["reports"],
                        "chunk_size": 2,
                    },
                )
                self.assertEqual(st, 200)
                self.assertEqual(streamed["mode"], "stream")
                self.assertEqual(streamed["total_dockets"], 3)

                st, routes = req_json("GET", "/routes")
                self.assertGreaterEqual(len(routes["routes"]), 14)

                st, ledger_doc = req_json("GET", "/api/guqin/ledger")
                self.assertTrue(ledger_doc["chain_verification"]["valid"])
            finally:
                httpd.shutdown()
                httpd.server_close()
                disp.close()

    def test_dirty_batch_sample_file_runs_cleanly_end_to_end(self) -> None:
        dirty_path = REPO_ROOT / "sample_data" / "degraded_dirty_zither_batch.json"
        dirty_data = json.loads(dirty_path.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp_dir:
            disp = GuqinLacquerDispatcher(
                db_path=Path(tmp_dir) / "dirty.sqlite",
                config_dir=REPO_ROOT / "configs",
            )
            try:
                first_res = disp.dispatch_request(dirty_data["dirty_requests"][0])
                self.assertEqual(first_res["zither_id"], "QIN-DIRTY-001")
                self.assertEqual(first_res["final_artisan_id"], "ART_SHEN_ANTLER")

                ood_res = disp.dispatch_request(dirty_data["dirty_requests"][1])
                self.assertTrue(ood_res["uplift_scoring"]["ood_rejected"])
                self.assertEqual(ood_res["final_artisan_id"], "TRAD_DEER_ANTLER_BASELINE")
            finally:
                disp.close()


if __name__ == "__main__":
    unittest.main()
