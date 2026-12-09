from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .dispatcher import GuqinLacquerDispatcher, default_sample_dir
from .guqin_uplift_eval import shifted_logsumexp, shifted_softmax
from .lacquer_wal_db import LacquerWalStore, ReadOnlyStorageError


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _cmd_demo(args: argparse.Namespace) -> int:
    sample_dir = default_sample_dir()
    req_data = json.loads(
        (sample_dir / "zither_restoration_requests.json").read_text(encoding="utf-8")
    )
    tel_data = json.loads(
        (sample_dir / "curated_crack_telemetry.json").read_text(encoding="utf-8")
    )

    with tempfile.TemporaryDirectory(prefix="guqin_demo_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        dispatcher = GuqinLacquerDispatcher(
            db_path=tmp_path / "registry.sqlite",
            config_dir=args.config_dir,
        )
        try:
            dispatches = [
                dispatcher.dispatch_request(item) for item in req_data["requests"]
            ]
            healthy_batch = tel_data["observation_batches"][0]
            guardrail = dispatcher.check_guardrail(healthy_batch)
            probe_slices = [
                {
                    "slice_id": "paulownia_antler_clean",
                    "relevant_artisans": ["ART_SHEN_ANTLER", "ART_ZHOU_THIN_BUFF"],
                    "predicted_artisans": ["ART_SHEN_ANTLER", "ART_ZHOU_THIN_BUFF", "TRAD_DEER_ANTLER_BASELINE"],
                    "outcome_labels": {"ART_SHEN_ANTLER": 1, "ART_ZHOU_THIN_BUFF": 1},
                    "uplift_scores": {"ART_SHEN_ANTLER": 0.08, "ART_ZHOU_THIN_BUFF": 0.04},
                    "crack_rate": 0.013,
                }
            ]
            probe_rep = dispatcher.run_probe(probe_slices, k=3)
            exported_path = dispatcher.ledger.atomic_export_json(tmp_path / "ledger_export.json")
            _print_json(
                {
                    "mode": "demo",
                    "health": dispatcher.health_status(),
                    "dispatches": dispatches,
                    "guardrail_check": guardrail,
                    "probe_report": probe_rep,
                    "ledger_chain": dispatcher.ledger_snapshot()["chain_verification"],
                    "exported_file_exists": exported_path.is_file(),
                }
            )
        finally:
            dispatcher.close()
    return 0


def _cmd_degraded(args: argparse.Namespace) -> int:
    sample_dir = default_sample_dir()
    dirty_data = json.loads(
        (sample_dir / "degraded_dirty_zither_batch.json").read_text(encoding="utf-8")
    )
    tel_data = json.loads(
        (sample_dir / "curated_crack_telemetry.json").read_text(encoding="utf-8")
    )

    with tempfile.TemporaryDirectory(prefix="guqin_degraded_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        dispatcher = GuqinLacquerDispatcher(
            db_path=tmp_path / "registry.sqlite",
            config_dir=args.config_dir,
        )
        try:
            dirty_dispatches = [
                dispatcher.dispatch_request(item) for item in dirty_data["dirty_requests"]
            ]
            extreme_logits = [500.0, 499.2, -500.0]
            extreme_lse = shifted_logsumexp(extreme_logits)
            extreme_probs = shifted_softmax(extreme_logits)

            surge_batch = tel_data["observation_batches"][1]
            breach_result = dispatcher.check_guardrail(
                surge_batch, auto_trip_registry=True
            )
            post_trip_dispatch = dispatcher.dispatch_request(dirty_data["dirty_requests"][0])
            probe_report = dispatcher.run_probe(
                dirty_data["degenerate_probe_slices"], k=3
            )

            # Demonstrate blocker-file readonly fallback
            blocker_file = tmp_path / "blocker_file"
            blocker_file.write_text("readonly-blocker", encoding="utf-8")
            ro_store = LacquerWalStore(blocker_file / "nested.sqlite", dispatcher.seed_snapshot)
            ro_write_blocked = False
            try:
                ro_store.commit_new_version("guqin_urushi_ortho_v1", 1, dispatcher.seed_snapshot)
            except ReadOnlyStorageError:
                ro_write_blocked = True

            _print_json(
                {
                    "mode": "degraded",
                    "dirty_dispatches": dirty_dispatches,
                    "extreme_logit_stability": {
                        "logits": extreme_logits,
                        "logsumexp": round(extreme_lse, 6),
                        "softmax_sum": round(sum(extreme_probs), 9),
                    },
                    "guardrail_breach_and_trip": breach_result,
                    "post_trip_fallback_dispatch": {
                        "final_artisan_id": post_trip_dispatch["final_artisan_id"],
                        "breaker_fallback": post_trip_dispatch["breaker_fallback"],
                        "halted_reasons": post_trip_dispatch["halted_reasons"],
                    },
                    "degenerate_probe_report": probe_report,
                    "readonly_fallback_check": {
                        "storage_mode": ro_store.storage_mode,
                        "write_rejected_cleanly": ro_write_blocked,
                    },
                    "downstream_caches": dispatcher.experiments_overview()["downstream_caches"],
                }
            )
        finally:
            dispatcher.close()
    return 0


def _cmd_dispatch(args: argparse.Namespace) -> int:
    if args.input:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    elif args.json:
        payload = json.loads(args.json)
    else:
        raise ValueError("dispatch requires --input <file> or --json <payload>")
    dispatcher = GuqinLacquerDispatcher(db_path=args.db_path, config_dir=args.config_dir)
    try:
        items = payload["requests"] if isinstance(payload, dict) and "requests" in payload else [payload]
        results = [dispatcher.dispatch_request(item) for item in items]
        _print_json({"results": results})
    finally:
        dispatcher.close()
    return 0


def _cmd_registry(args: argparse.Namespace) -> int:
    dispatcher = GuqinLacquerDispatcher(db_path=args.db_path, config_dir=args.config_dir)
    try:
        if args.action == "list":
            _print_json(dispatcher.experiments_overview())
        elif args.action == "publish":
            if not args.snapshot_file:
                raise ValueError("registry publish requires --snapshot-file")
            snapshot = json.loads(Path(args.snapshot_file).read_text(encoding="utf-8"))
            _print_json(dispatcher.publish_experiment_suite(args.expected_version, snapshot))
        elif args.action == "rollback":
            if args.target_version is None:
                raise ValueError("registry rollback requires --target-version")
            _print_json(
                dispatcher.rollback_experiment_suite(args.expected_version, args.target_version)
            )
        elif args.action == "trip":
            _print_json(
                dispatcher.trip_experiment_suite(
                    args.expected_version, args.reason or "MANUAL_CLI_TRIP"
                )
            )
    finally:
        dispatcher.close()
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    slices = data["degenerate_probe_slices"] if "degenerate_probe_slices" in data else data.get("slices", data)
    if not isinstance(slices, list):
        slices = [slices]
    dispatcher = GuqinLacquerDispatcher(db_path=args.db_path, config_dir=args.config_dir)
    try:
        _print_json(dispatcher.run_probe(slices, k=args.k))
    finally:
        dispatcher.close()
    return 0


def _cmd_halt(args: argparse.Namespace) -> int:
    dispatcher = GuqinLacquerDispatcher(db_path=args.db_path, config_dir=args.config_dir)
    try:
        if args.action == "docket":
            _print_json(dispatcher.halt_docket(executable_only=args.executable_only))
        elif args.action == "report":
            if not args.input:
                raise ValueError("halt report requires --input <docket-file>")
            payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
            reports = (
                payload["reports"]
                if isinstance(payload, dict) and "reports" in payload
                else payload
            )
            if not isinstance(reports, list):
                reports = [reports]
            results = [dispatcher.submit_workshop_report(item) for item in reports]
            _print_json({"results": results})
        elif args.action == "retract":
            if not args.experiment_id or not args.report_id:
                raise ValueError("halt retract requires --experiment-id and --report-id")
            _print_json(
                dispatcher.retract_workshop_report(
                    args.experiment_id,
                    args.report_id,
                    args.timestamp_utc,
                    args.operator,
                )
            )
        elif args.action == "execute":
            if not args.experiment_id or not args.timestamp_utc:
                raise ValueError("halt execute requires --experiment-id and --timestamp-utc")
            _print_json(
                dispatcher.execute_halt(
                    args.experiment_id, args.timestamp_utc, args.operator
                )
            )
        elif args.action == "verify":
            if not args.experiment_id or not args.input:
                raise ValueError("halt verify requires --experiment-id and --input <file>")
            payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
            dockets = (
                payload["dockets"]
                if isinstance(payload, dict) and "dockets" in payload
                else payload
            )
            chunk_size = args.chunk_size if args.chunk_size > 0 else None
            _print_json(
                dispatcher.verify_halt_dockets(args.experiment_id, dockets, chunk_size)
            )
    finally:
        dispatcher.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="guqin-lacquer-ab",
        description="Guqin raw-urushi ash-ground restoration A/B router and crack-rate breaker CLI",
    )
    parser.add_argument("--db-path", default=None, help="Path to SQLite WAL registry DB")
    parser.add_argument("--config-dir", default=None, help="Path to config JSON directory")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run clean end-to-end demonstration")
    sub.add_parser("degraded", help="Run dirty-data, extreme-logit, breaker, and readonly fallback demo")

    p_dispatch = sub.add_parser("dispatch", help="Dispatch guqin restoration request(s)")
    p_dispatch.add_argument("--input", help="JSON file containing a request or {requests: [...]}")
    p_dispatch.add_argument("--json", help="Inline JSON request payload")

    p_reg = sub.add_parser("registry", help="Manage versioned experiment suite")
    p_reg.add_argument("action", choices=["list", "publish", "rollback", "trip"])
    p_reg.add_argument("--expected-version", type=int, default=1)
    p_reg.add_argument("--target-version", type=int, default=None)
    p_reg.add_argument("--snapshot-file", default=None)
    p_reg.add_argument("--reason", default="")

    p_probe = sub.add_parser("probe", help="Evaluate offline recommendation probe slices")
    p_probe.add_argument("--input", required=True, help="JSON file with slices")
    p_probe.add_argument("--k", type=int, default=3)

    p_halt = sub.add_parser(
        "halt", help="Halt-adjudication docket: review, execute, retract, and verify"
    )
    p_halt.add_argument(
        "action", choices=["docket", "report", "retract", "execute", "verify"]
    )
    p_halt.add_argument("--input", default=None, help="JSON file for report/verify")
    p_halt.add_argument("--experiment-id", default=None)
    p_halt.add_argument("--report-id", default=None)
    p_halt.add_argument("--timestamp-utc", default=None)
    p_halt.add_argument("--operator", default="unspecified")
    p_halt.add_argument("--executable-only", action="store_true")
    p_halt.add_argument(
        "--chunk-size",
        type=int,
        default=256,
        help="0 or negative selects materialised whole-batch verification",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "demo":
        return _cmd_demo(args)
    if args.command == "degraded":
        return _cmd_degraded(args)
    if args.command == "dispatch":
        return _cmd_dispatch(args)
    if args.command == "registry":
        return _cmd_registry(args)
    if args.command == "probe":
        return _cmd_probe(args)
    if args.command == "halt":
        return _cmd_halt(args)
    parser.error(f"Unknown command {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
