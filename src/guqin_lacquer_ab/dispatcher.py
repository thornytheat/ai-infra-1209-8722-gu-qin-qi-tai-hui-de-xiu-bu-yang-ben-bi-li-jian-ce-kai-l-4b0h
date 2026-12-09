from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .crackle_srm_watchdog import CrackleSrmWatchdogService
from .guqin_ab_ledger import GuqinAbLedgerService
from .guqin_uplift_eval import GuqinUpliftEvalService
from .halt_adjudication import HaltAdjudicationService
from .lacquer_exp_registry import LacquerExpRegistryService
from .lacquer_wal_db import LacquerWalStore
from .peel_fault_breaker import GuardrailCheckInput, PeelFaultBreakerService
from .urushi_ortho_matrix import UrushiOrthoMatrixService
from .zither_ab_probe import ZitherAbProbeService
from .zither_req_router import ZitherRequestRouterService


def default_config_dir() -> Path:
    env_dir = os.environ.get("GUQIN_CONFIG_DIR")
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parents[2] / "configs"


def default_sample_dir() -> Path:
    env_dir = os.environ.get("GUQIN_SAMPLE_DIR")
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parents[2] / "sample_data"


class GuqinLacquerDispatcher:
    """Coordinates all eight guqin A/B routing, guardrail, registry, and probe services."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        config_dir: str | Path | None = None,
    ) -> None:
        cfg_dir = Path(config_dir) if config_dir is not None else default_config_dir()
        seed_path = cfg_dir / "urushi_layers_seed.json"
        policy_path = cfg_dir / "artisan_craft_policies.json"
        self.seed_snapshot: dict[str, Any] = json.loads(seed_path.read_text(encoding="utf-8"))
        self.policy_config: dict[str, Any] = json.loads(policy_path.read_text(encoding="utf-8"))

        target_db = (
            Path(db_path)
            if db_path is not None
            else Path(
                os.environ.get(
                    "GUQIN_DB_PATH", "/tmp/guqin_lacquer_ab/registry.sqlite"
                )
            )
        )
        self.store = LacquerWalStore(target_db, self.seed_snapshot)
        suite_id = str(self.seed_snapshot.get("suite_id", "guqin_urushi_ortho_v1"))

        self.router = ZitherRequestRouterService()
        self.ortho_matrix = UrushiOrthoMatrixService()
        self.watchdog = CrackleSrmWatchdogService()
        self.breaker = PeelFaultBreakerService()
        self.uplift_eval = GuqinUpliftEvalService(self.policy_config)
        self.ledger = GuqinAbLedgerService()
        self.probe = ZitherAbProbeService()

        self.registry = LacquerExpRegistryService(self.store, suite_id=suite_id)
        self.halt_adjudicator = HaltAdjudicationService()
        self.registry.register_subscriber("urushi_ortho_matrix", self.ortho_matrix)
        self.registry.register_subscriber("peel_fault_breaker", self.breaker)
        self.registry.register_subscriber("guqin_ab_ledger", self.ledger)
        self.registry.register_subscriber("halt_adjudication", self.halt_adjudicator)

    def health_status(self) -> dict[str, Any]:
        active = self.registry.get_active_record()
        return {
            "status": "ok",
            "suite_id": active.suite_id,
            "version": active.version,
            "config_hash": active.config_hash,
            "storage_mode": self.store.storage_mode,
            "breaker_tripped": self.breaker.is_globally_tripped or active.breaker_tripped,
            "subscribers": list(self.registry.registered_subscribers()),
            "halt_adjudication": self.halt_adjudicator.cache_diagnostics(),
        }

    def experiments_overview(self) -> dict[str, Any]:
        active = self.registry.get_active_record()
        return {
            "active": active.to_dict(),
            "storage_mode": self.store.storage_mode,
            "fallback_reason": self.store.fallback_reason,
            "history": self.registry.list_history(),
            "downstream_caches": {
                "urushi_ortho_matrix": self.ortho_matrix.cache_diagnostics(),
                "peel_fault_breaker": self.breaker.cache_diagnostics(),
                "guqin_ab_ledger": self.ledger.cache_diagnostics(),
                "halt_adjudication": self.halt_adjudicator.cache_diagnostics(),
            },
        }

    def dispatch_request(self, raw_payload: dict[str, Any]) -> dict[str, Any]:
        norm_req = self.router.normalize_request(raw_payload)
        ortho_verdict = self.ortho_matrix.allocate_slots(
            routing_key=norm_req.routing_key,
            soundboard_wood=norm_req.soundboard_wood,
            ash_ground=norm_req.ash_ground,
        )

        halted_reasons: list[str] = []
        active_allocations: list[dict[str, Any]] = []
        for slot in ortho_verdict.allocations:
            halted, fallback_craft = self.breaker.is_experiment_halted(
                slot.experiment_id, norm_req.timestamp_utc
            )
            docket_halted = self.halt_adjudicator.is_experiment_halted(slot.experiment_id)
            if halted or docket_halted:
                reason = (
                    f"{slot.experiment_id}->fallback:{fallback_craft}"
                    if halted
                    else f"{slot.experiment_id}->fallback:HALT_DOCKET_EXECUTED"
                )
                halted_reasons.append(reason)
            else:
                active_allocations.append(slot.to_dict())

        in_window, _ = self.breaker.check_observation_window(norm_req.timestamp_utc)
        if not in_window:
            halted_reasons.append("OUTSIDE_UTC_HALF_OPEN_WINDOW")
        if self.breaker.is_globally_tripped:
            halted_reasons.append("GLOBAL_BREAKER_TRIPPED")

        treatment_boost = 0.03 * sum(
            1 for a in active_allocations if a["arm_id"] != "control"
        )
        uplift_verdict = self.uplift_eval.score_candidates(
            candidate_logits=norm_req.candidate_logits,
            curing_humidity_rh=norm_req.curing_humidity_rh,
            urushi_coats=norm_req.urushi_coats,
            soundboard_wood=norm_req.soundboard_wood,
            ash_ground=norm_req.ash_ground,
            experiment_boost=treatment_boost,
        )

        breaker_fallback = bool(halted_reasons)
        final_artisan = (
            self.uplift_eval.baseline_artisan_id
            if (breaker_fallback or uplift_verdict.ood_rejected)
            else uplift_verdict.recommended_artisan_id
        )

        verdict_body = {
            "zither_id": norm_req.zither_id,
            "config_hash": ortho_verdict.config_hash,
            "version": ortho_verdict.version,
            "final_artisan_id": final_artisan,
            "breaker_fallback": breaker_fallback,
            "halted_reasons": halted_reasons,
            "normalized_request": norm_req.to_dict(),
            "ortho_routing": ortho_verdict.to_dict(),
            "active_allocations": active_allocations,
            "uplift_scoring": uplift_verdict.to_dict(),
        }
        entry = self.ledger.append_entry(
            event_type="DISPATCH_VERDICT",
            payload={
                "zither_id": norm_req.zither_id,
                "routing_key": norm_req.routing_key,
                "final_artisan_id": final_artisan,
                "breaker_fallback": breaker_fallback,
                "ood_rejected": uplift_verdict.ood_rejected,
            },
            config_hash=ortho_verdict.config_hash,
            timestamp_utc=norm_req.timestamp_utc,
        )
        verdict_body["ledger_entry_hash"] = entry.entry_hash
        verdict_body["ledger_seq"] = entry.seq
        return verdict_body

    def check_guardrail(
        self, batch_payload: dict[str, Any], auto_trip_registry: bool = False
    ) -> dict[str, Any]:
        batch_id = str(batch_payload.get("batch_id", "batch_adhoc"))
        experiment_id = str(batch_payload["experiment_id"])
        ts_utc = str(batch_payload.get("timestamp_utc", "2026-06-15T12:00:00Z"))
        diagnosis = self.watchdog.diagnose_batch(
            batch_id=batch_id,
            experiment_id=experiment_id,
            observed_arm_counts=dict(batch_payload["observed_arm_counts"]),
            target_arm_ratios=dict(batch_payload["target_arm_ratios"]),
            crack_observations=list(batch_payload["crack_observations"]),
            peel_observations=list(batch_payload["peel_observations"]),
        )
        total_zithers = int(
            batch_payload.get("total_zithers", diagnosis.srm_result.total_observations)
        )
        receipt = self.breaker.evaluate_guardrail(
            GuardrailCheckInput(
                experiment_id=experiment_id,
                timestamp_utc=ts_utc,
                total_zithers=total_zithers,
                mean_crack_rate=diagnosis.crack_stats.mean,
                mean_peel_rate=diagnosis.peel_stats.mean,
                srm_detected=diagnosis.srm_result.srm_detected,
                srm_p_value=diagnosis.srm_result.p_value,
            )
        )

        registry_trip_result: dict[str, Any] | None = None
        if auto_trip_registry and receipt.tripped and not self.store.is_readonly:
            active = self.registry.get_active_record()
            if not active.breaker_tripped:
                trip_res = self.registry.trip_breaker(
                    expected_version=active.version,
                    reason=";".join(receipt.breach_reasons),
                )
                registry_trip_result = trip_res.to_dict()

        entry = self.ledger.append_entry(
            event_type="GUARDRAIL_CHECK",
            payload={
                "batch_id": batch_id,
                "experiment_id": experiment_id,
                "tripped": receipt.tripped,
                "breach_reasons": list(receipt.breach_reasons),
                "srm_p_value": round(diagnosis.srm_result.p_value, 8),
                "mean_crack_rate": round(diagnosis.crack_stats.mean, 6),
                "mean_peel_rate": round(diagnosis.peel_stats.mean, 6),
            },
            config_hash=self.breaker.cached_config_hash,
            timestamp_utc=receipt.checked_at_utc,
        )
        return {
            "diagnosis": diagnosis.to_dict(),
            "breaker_receipt": receipt.to_dict(),
            "registry_trip": registry_trip_result,
            "ledger_entry_hash": entry.entry_hash,
        }

    def publish_experiment_suite(
        self, expected_version: int, new_snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        res = self.registry.publish_version(expected_version, new_snapshot)
        return res.to_dict()

    def rollback_experiment_suite(
        self, expected_version: int, target_version: int
    ) -> dict[str, Any]:
        res = self.registry.rollback_to_version(expected_version, target_version)
        return res.to_dict()

    def trip_experiment_suite(self, expected_version: int, reason: str) -> dict[str, Any]:
        res = self.registry.trip_breaker(expected_version, reason)
        return res.to_dict()

    def ledger_snapshot(self, limit: int | None = None) -> dict[str, Any]:
        verification = self.ledger.verify_chain()
        return {
            "active_config_hash": self.ledger.active_config_hash,
            "chain_verification": verification.to_dict(),
            "entries": self.ledger.entries(limit=limit),
        }

    def run_probe(self, slices: list[dict[str, Any]], k: int = 3) -> dict[str, Any]:
        return self.probe.evaluate_suite(slices, k=k).to_dict()

    # --------------------------------------------------------- halt adjudication

    def submit_workshop_report(self, payload: dict[str, Any]) -> dict[str, Any]:
        receipt = self.halt_adjudicator.submit_report(payload)
        entry = self.ledger.append_entry(
            event_type="HALT_REPORT_SUBMITTED",
            payload={
                "experiment_id": payload.get("experiment_id"),
                "report_id": payload.get("report_id"),
                "workshop_id": payload.get("workshop_id"),
                "applied": receipt.applied,
                "duplicate_ignored": receipt.duplicate_ignored,
                "verdict_state": receipt.verdict.state,
                "adjudication_id": receipt.verdict.adjudication_id,
            },
            timestamp_utc=receipt.verdict.checked_at_utc or None,
        )
        body = receipt.to_dict()
        body["ledger_entry_hash"] = entry.entry_hash
        body["ledger_seq"] = entry.seq
        return body

    def retract_workshop_report(
        self,
        experiment_id: str,
        report_id: str,
        timestamp_utc: str | None = None,
        operator: str = "unspecified",
    ) -> dict[str, Any]:
        receipt = self.halt_adjudicator.retract_report(
            experiment_id, report_id, timestamp_utc
        )
        entry = self.ledger.append_entry(
            event_type="HALT_REPORT_RETRACTED",
            payload={
                "experiment_id": experiment_id,
                "report_id": report_id,
                "operator": operator,
                "retracted": receipt.retracted,
                "restored": receipt.restored,
                "verdict_state": receipt.verdict.state,
                "adjudication_id": receipt.verdict.adjudication_id,
            },
            timestamp_utc=timestamp_utc or receipt.verdict.checked_at_utc or None,
        )
        body = receipt.to_dict()
        body["ledger_entry_hash"] = entry.entry_hash
        body["ledger_seq"] = entry.seq
        return body

    def execute_halt(
        self, experiment_id: str, timestamp_utc: str, operator: str = "unspecified"
    ) -> dict[str, Any]:
        receipt = self.halt_adjudicator.execute_halt(
            experiment_id, timestamp_utc, operator
        )
        entry = self.ledger.append_entry(
            event_type="HALT_DECISION_EXECUTED" if receipt.executed else "HALT_DECISION_DEFERRED",
            payload={
                "experiment_id": experiment_id,
                "executed": receipt.executed,
                "already_executed": receipt.already_executed,
                "operator": operator,
                "verdict_state": receipt.verdict.state,
                "halt_reasons": list(receipt.verdict.halt_reasons),
                "adjudication_id": receipt.verdict.adjudication_id,
            },
            timestamp_utc=timestamp_utc,
        )
        body = receipt.to_dict()
        body["ledger_entry_hash"] = entry.entry_hash
        body["ledger_seq"] = entry.seq
        return body

    def halt_docket(self, executable_only: bool = False) -> dict[str, Any]:
        queue = self.halt_adjudicator.execution_queue()
        if executable_only:
            queue = [item for item in queue if item["executable_now"]]
        return {
            "config_hash": self.breaker.cached_config_hash,
            "version": self.registry.get_active_record().version,
            "executable_first": True,
            "entries": queue,
        }

    def verify_halt_dockets(
        self,
        experiment_id: str,
        dockets: list[dict[str, Any]],
        chunk_size: int | None = None,
    ) -> dict[str, Any]:
        if chunk_size is None:
            memo = self.halt_adjudicator.verify_dockets_materialized(
                experiment_id, dockets
            )
        else:
            memo = self.halt_adjudicator.verify_dockets_stream(
                experiment_id, iter(dockets), chunk_size=chunk_size
            )
        entry = self.ledger.append_entry(
            event_type="HALT_DOCKET_VERIFIED",
            payload={
                "experiment_id": experiment_id,
                "total_dockets": memo.total_dockets,
                "chunk_size": chunk_size,
                "mode": "stream" if chunk_size is not None else "materialized",
                "srm_srm_detected": (
                    None if memo.srm is None else memo.srm.srm_detected
                ),
            },
            timestamp_utc=None,
        )
        body = memo.to_dict()
        body["mode"] = "stream" if chunk_size is not None else "materialized"
        body["ledger_entry_hash"] = entry.entry_hash
        body["ledger_seq"] = entry.seq
        return body


    def close(self) -> None:
        self.store.close()
