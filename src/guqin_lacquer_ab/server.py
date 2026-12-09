from __future__ import annotations

import argparse
import json
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .crackle_srm_watchdog import TelemetryInputError
from .dispatcher import GuqinLacquerDispatcher
from .guqin_uplift_eval import UpliftEvaluationError
from .lacquer_exp_registry import RegistryPolicyError
from .lacquer_wal_db import OptimisticLockConflictError, ReadOnlyStorageError
from .peel_fault_breaker import WindowContractError
from .urushi_ortho_matrix import OrthoAllocationConflictError
from .zither_req_router import ZitherRequestValidationError


ROUTE_CATALOG: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "summary": "Service health, storage_mode, and config_hash"},
    {"method": "GET", "path": "/routes", "summary": "Available HTTP JSON endpoints"},
    {"method": "GET", "path": "/api/guqin/experiments", "summary": "Active suite, history, and downstream cache state"},
    {"method": "POST", "path": "/api/guqin/experiments/publish", "summary": "Optimistic-lock publish new experiment suite"},
    {"method": "POST", "path": "/api/guqin/experiments/rollback", "summary": "Optimistic-lock rollback to target version"},
    {"method": "POST", "path": "/api/guqin/dispatch", "summary": "Orthogonal A/B dispatch and artisan recommendation"},
    {"method": "POST", "path": "/api/guqin/guardrail/check", "summary": "SRM + crack/peel guardrail evaluation and auto-trip"},
    {"method": "POST", "path": "/api/guqin/halt/report", "summary": "Submit an idempotent workshop batch report to the halt docket"},
    {"method": "POST", "path": "/api/guqin/halt/retract", "summary": "Retract a mistaken report and re-adjudicate (restores false halts)"},
    {"method": "POST", "path": "/api/guqin/halt/execute", "summary": "Execute a halt only if the docket adjudicates it executable now"},
    {"method": "GET", "path": "/api/guqin/halt/docket", "summary": "Reviewable halt docket ordered with executable-first entries"},
    {"method": "POST", "path": "/api/guqin/halt/verify", "summary": "Verify a large docket batch with bounded-memory streaming"},
    {"method": "GET", "path": "/api/guqin/ledger", "summary": "SHA-256 hash-chain audit ledger and verification"},
    {"method": "POST", "path": "/api/guqin/probe", "summary": "Offline uplift and guardrail slice evaluation"},
]


def make_handler(dispatcher: GuqinLacquerDispatcher) -> type[BaseHTTPRequestHandler]:
    class GuqinApiHandler(BaseHTTPRequestHandler):
        server_version = "GuqinLacquerAB/1.0"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _read_json_body(self) -> dict[str, Any]:
            length_raw = self.headers.get("Content-Length", "0")
            length = int(length_raw)
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON request body must be an object")
            return parsed

        def _handle_error(self, exc: Exception) -> None:
            if isinstance(exc, OptimisticLockConflictError):
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": "OPTIMISTIC_LOCK_CONFLICT",
                        "detail": str(exc),
                        "expected_version": exc.expected_version,
                        "actual_version": exc.actual_version,
                    },
                )
            elif isinstance(exc, ReadOnlyStorageError):
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "READONLY_STORAGE_FALLBACK", "detail": str(exc)},
                )
            elif isinstance(
                exc,
                (
                    ZitherRequestValidationError,
                    OrthoAllocationConflictError,
                    TelemetryInputError,
                    WindowContractError,
                    UpliftEvaluationError,
                    RegistryPolicyError,
                    ValueError,
                    KeyError,
                    json.JSONDecodeError,
                ),
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": type(exc).__name__, "detail": str(exc)},
                )
            else:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "INTERNAL_ERROR", "detail": str(exc)},
                )

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            try:
                if path == "/healthz":
                    self._send_json(HTTPStatus.OK, dispatcher.health_status())
                elif path == "/routes":
                    self._send_json(HTTPStatus.OK, {"routes": ROUTE_CATALOG})
                elif path == "/api/guqin/experiments":
                    self._send_json(HTTPStatus.OK, dispatcher.experiments_overview())
                elif path == "/api/guqin/ledger":
                    limit_str = query.get("limit", [None])[0]
                    limit = int(limit_str) if limit_str is not None else None
                    self._send_json(HTTPStatus.OK, dispatcher.ledger_snapshot(limit=limit))
                elif path == "/api/guqin/halt/docket":
                    exec_only = query.get("executable_only", ["0"])[0].lower() in {
                        "1",
                        "true",
                        "yes",
                    }
                    self._send_json(
                        HTTPStatus.OK,
                        dispatcher.halt_docket(executable_only=exec_only),
                    )
                else:
                    self._send_json(
                        HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path}
                    )
            except Exception as exc:
                self._handle_error(exc)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/guqin/experiments/publish":
                    expected = int(body["expected_version"])
                    snapshot = body["snapshot"]
                    res = dispatcher.publish_experiment_suite(expected, snapshot)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/experiments/rollback":
                    expected = int(body["expected_version"])
                    target = int(body["target_version"])
                    res = dispatcher.rollback_experiment_suite(expected, target)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/dispatch":
                    res = dispatcher.dispatch_request(body)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/guardrail/check":
                    auto_trip = bool(body.get("auto_trip_registry", True))
                    res = dispatcher.check_guardrail(body, auto_trip_registry=auto_trip)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/probe":
                    slices = body.get("slices", [])
                    k = int(body.get("k", 3))
                    res = dispatcher.run_probe(slices, k=k)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/halt/report":
                    res = dispatcher.submit_workshop_report(body)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/halt/retract":
                    exp = str(body["experiment_id"])
                    rid = str(body["report_id"])
                    ts = body.get("timestamp_utc")
                    operator = str(body.get("operator", "unspecified"))
                    res = dispatcher.retract_workshop_report(exp, rid, ts, operator)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/halt/execute":
                    exp = str(body["experiment_id"])
                    ts = str(body["timestamp_utc"])
                    operator = str(body.get("operator", "unspecified"))
                    res = dispatcher.execute_halt(exp, ts, operator)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/guqin/halt/verify":
                    exp = str(body["experiment_id"])
                    dockets = body.get("dockets", [])
                    if not isinstance(dockets, list):
                        raise ValueError("'dockets' must be a list")
                    chunk_raw = body.get("chunk_size")
                    chunk_size = None if chunk_raw is None else int(chunk_raw)
                    res = dispatcher.verify_halt_dockets(exp, dockets, chunk_size)
                    self._send_json(HTTPStatus.OK, res)
                else:
                    self._send_json(
                        HTTPStatus.NOT_FOUND, {"error": "NOT_FOUND", "path": path}
                    )
            except Exception as exc:
                self._handle_error(exc)

    return GuqinApiHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | None = None,
    config_dir: str | None = None,
) -> tuple[ThreadingHTTPServer, GuqinLacquerDispatcher]:
    dispatcher = GuqinLacquerDispatcher(db_path=db_path, config_dir=config_dir)
    handler_cls = make_handler(dispatcher)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    return httpd, dispatcher


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Guqin Lacquer A/B HTTP JSON Server")
    parser.add_argument("--host", default=os.environ.get("GUQIN_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("GUQIN_PORT", "8000")))
    parser.add_argument("--db-path", default=os.environ.get("GUQIN_DB_PATH"))
    parser.add_argument("--config-dir", default=os.environ.get("GUQIN_CONFIG_DIR"))
    args = parser.parse_args(argv)

    httpd, dispatcher = create_server(
        host=args.host,
        port=args.port,
        db_path=args.db_path,
        config_dir=args.config_dir,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        dispatcher.close()


if __name__ == "__main__":
    main()
