from __future__ import annotations

import hashlib
import json
import random
import tracemalloc
import unittest

from guqin_lacquer_ab.crackle_srm_watchdog import CrackleSrmWatchdogService
from guqin_lacquer_ab.halt_adjudication import (
    HALT_STATE_DEFER,
    HALT_STATE_EXECUTE,
    HALT_STATE_HALTED,
    HALT_STATE_INSUFFICIENT,
    HALT_STATE_RUNNING,
    ExperimentCohortSpec,
    HaltAdjudicationError,
    HaltAdjudicationService,
    HaltPolicySpec,
    WorkshopReport,
)

EXPERIMENT_ID = "exp_antler_graded"


def _policy(**overrides) -> HaltPolicySpec:
    base = {
        "target_arm_ratios": {"control": 0.5, "treatment": 0.5},
        "max_crack_rate": 0.045,
        "max_peel_rate": 0.030,
        "srm_alpha": 0.001,
        "min_observations": 20,
        "expected_total_zithers": 250,
        "urgent_breach_multiplier": 2.0,
    }
    base.update(overrides)
    return HaltPolicySpec.from_dict(base)


def _service(policy: HaltPolicySpec | None = None) -> HaltAdjudicationService:
    cohort = ExperimentCohortSpec(
        experiment_id=EXPERIMENT_ID,
        workshops=("WS_A", "WS_B", "WS_C", "WS_D"),
        policy=policy or _policy(),
    )
    return HaltAdjudicationService(cohorts=[cohort])


def _report(
    report_id: str,
    idempotency_key: str,
    workshop: str,
    *,
    control: int = 0,
    treatment: int = 0,
    cracks: tuple[float, ...] = (),
    peels: tuple[float, ...] = (),
    ts: str = "2026-06-16T04:00:00Z",
    experiment_id: str = EXPERIMENT_ID,
) -> dict:
    return {
        "report_id": report_id,
        "idempotency_key": idempotency_key,
        "experiment_id": experiment_id,
        "workshop_id": workshop,
        "timestamp_utc": ts,
        "observed_arm_counts": {"control": control, "treatment": treatment},
        "crack_observations": list(cracks),
        "peel_observations": list(peels),
    }


def _healthy_cycle(base: int = 60) -> list[dict]:
    return [
        _report(f"H-{ws}", f"h-{ws}", ws, control=base, treatment=base,
                cracks=(0.012, 0.013, 0.011), peels=(0.005, 0.004, 0.006))
        for ws in ("WS_A", "WS_B", "WS_C", "WS_D")
    ]


class TestHaltAdjudication(unittest.TestCase):
    def test_out_of_order_split_reports_match_whole_batch_verification(self) -> None:
        svc = _service()
        reports = [
            _report("R3", "k3", "WS_C", control=60, treatment=15,
                    cracks=(0.075, 0.082, 0.081, 0.069, 0.077, 0.081, 0.085),
                    peels=(0.048, 0.052, 0.044, 0.046, 0.049)),
            _report("R1", "k1", "WS_A", control=20, treatment=20,
                    cracks=(0.079, 0.077, 0.085), peels=(0.046, 0.049)),
            _report("R2", "k2", "WS_B", control=45, treatment=25,
                    cracks=(0.064, 0.071, 0.068), peels=(0.041, 0.045, 0.047)),
        ]
        for item in reports:
            svc.submit_report(item)
        merged = svc.verify_dockets_materialized(EXPERIMENT_ID, reports)
        # Every report counted exactly once: 250 total, all crack samples preserved.
        self.assertEqual(merged.stats.total_zithers, 185)
        self.assertEqual(merged.stats.observed_arm_counts, {"control": 125, "treatment": 60})
        self.assertEqual(merged.stats.crack_count, 13)

        # Same reports delivered in a different order and via the service docket agree.
        svc2 = _service()
        for item in reversed(reports):
            svc2.submit_report(item)
        self.assertEqual(
            svc.adjudicate(EXPERIMENT_ID).stats.to_dict(),
            svc2.adjudicate(EXPERIMENT_ID).stats.to_dict(),
        )
        self.assertEqual(merged.stats.crack_mean, svc.adjudicate(EXPERIMENT_ID).stats.crack_mean)

    def test_sample_ratio_matches_batched_verification_not_last_report(self) -> None:
        svc = _service()
        # A single skewed report alone would look like SRM, but more reports restore ratio.
        svc.submit_report(_report("A1", "a1", "WS_A", control=80, treatment=20,
                                  cracks=(0.050,)))
        early = svc.adjudicate(EXPERIMENT_ID)
        self.assertGreater(early.stats.observed_arm_counts["control"],
                           early.stats.observed_arm_counts["treatment"])
        for ws, c, t in (("WS_B", 20, 80), ("WS_C", 50, 50), ("WS_D", 50, 50)):
            svc.submit_report(_report(f"{ws}-1", f"{ws}-1", ws, control=c, treatment=t,
                                      cracks=(0.014,)))
        final = svc.adjudicate(EXPERIMENT_ID)
        self.assertEqual(final.stats.observed_arm_counts, {"control": 200, "treatment": 200})
        self.assertFalse(final.srm.srm_detected)

    def test_concurrent_retry_with_same_idempotency_key_applies_once(self) -> None:
        svc = _service()
        payload = _report("D1", "dup-key", "WS_A", control=10, treatment=10,
                          cracks=(0.012,))
        first = svc.submit_report(payload)
        self.assertTrue(first.applied)
        self.assertFalse(first.duplicate_ignored)
        for _ in range(3):
            retry = svc.submit_report(payload)
            self.assertFalse(retry.applied)
            self.assertTrue(retry.duplicate_ignored)
        verdict = svc.adjudicate(EXPERIMENT_ID)
        self.assertEqual(verdict.stats.total_zithers, 20)
        self.assertEqual(verdict.active_report_ids, ("D1",))
        self.assertEqual(sum(1 for e in svc.audit_log() if e["event_type"] ==
                             "HALT_REPORT_SUBMITTED"), 4)

    def test_idempotency_key_collision_with_different_payload_is_rejected(self) -> None:
        svc = _service()
        svc.submit_report(_report("D1", "same-key", "WS_A", control=10, treatment=10))
        with self.assertRaises(HaltAdjudicationError) as ctx:
            svc.submit_report(_report("D2", "same-key", "WS_A", control=15, treatment=15))
        self.assertEqual(ctx.exception.code, "IDEMPOTENCY_KEY_REUSE")

    def test_reports_from_unlisted_workshop_are_rejected(self) -> None:
        svc = _service()
        with self.assertRaises(HaltAdjudicationError) as ctx:
            svc.submit_report(_report("X1", "x1", "WS_ROGUE", control=5, treatment=5))
        self.assertEqual(ctx.exception.code, "WORKSHOP_NOT_IN_ROSTER")

    def test_retracting_the_bad_report_restores_a_falsely_halted_experiment(self) -> None:
        svc = _service()
        # Healthy reports for three workshops.
        for item in _healthy_cycle()[:3]:
            svc.submit_report(item)
        # A mistaken surge report from the fourth workshop trips an execution.
        bad = _report("BAD", "bad", "WS_D", control=60, treatment=60,
                      cracks=(0.120,) * 5, peels=(0.100,) * 5)
        svc.submit_report(bad)
        receipt = svc.execute_halt(EXPERIMENT_ID, "2026-06-16T06:00:00Z")
        self.assertTrue(receipt.executed)
        self.assertEqual(receipt.verdict.state, HALT_STATE_HALTED)
        self.assertTrue(svc.is_experiment_halted(EXPERIMENT_ID))

        retract = svc.retract_report(EXPERIMENT_ID, "BAD", "2026-06-16T07:00:00Z")
        self.assertTrue(retract.retracted)
        self.assertTrue(retract.restored)
        self.assertEqual(retract.verdict.state, HALT_STATE_RUNNING)
        self.assertFalse(svc.is_experiment_halted(EXPERIMENT_ID))
        self.assertEqual(retract.verdict.active_report_ids,
                         ("H-WS_A", "H-WS_B", "H-WS_C"))
        self.assertEqual(retract.verdict.retracted_report_ids, ("BAD",))

    def test_retraction_keeps_still_alerting_experiment_halted(self) -> None:
        svc = _service()
        good = _report("GOOD", "good", "WS_A", control=40, treatment=40,
                       cracks=(0.013,) * 4, peels=(0.005,) * 4)
        bad_one = _report("BAD", "bad", "WS_B", control=40, treatment=40,
                          cracks=(0.075,) * 4, peels=(0.031,) * 4)
        still_bad = _report("STILL", "still", "WS_C", control=40, treatment=40,
                            cracks=(0.080,) * 4, peels=(0.040,) * 4)
        for item in (good, bad_one, still_bad):
            svc.submit_report(item)
        svc.execute_halt(EXPERIMENT_ID, "2026-06-16T06:00:00Z")
        self.assertTrue(svc.is_experiment_halted(EXPERIMENT_ID))

        retract = svc.retract_report(EXPERIMENT_ID, "BAD", "2026-06-16T07:00:00Z")
        self.assertFalse(retract.restored)
        self.assertTrue(svc.is_experiment_halted(EXPERIMENT_ID))
        self.assertEqual(retract.verdict.state, HALT_STATE_HALTED)

        # A fresh check (a new report) also keeps it halted while STILL alerts.
        svc.submit_report(_report("EXTRA", "extra", "WS_D", control=40, treatment=40,
                                  cracks=(0.078,) * 3))
        self.assertTrue(svc.is_experiment_halted(EXPERIMENT_ID))
        self.assertTrue(any("CRACK_RATE_BREACH" in r
                            for r in svc.adjudicate(EXPERIMENT_ID).halt_reasons))

    def test_pending_workshops_defer_when_breach_may_dilute(self) -> None:
        svc = _service()
        # Partial report with a breach that is not urgent; two workshops still missing.
        svc.submit_report(_report("P1", "p1", "WS_A", control=25, treatment=25,
                                  cracks=(0.060, 0.061, 0.058)))
        verdict = svc.adjudicate(EXPERIMENT_ID)
        self.assertEqual(verdict.state, HALT_STATE_DEFER)
        self.assertFalse(verdict.executable_now)
        self.assertTrue(verdict.warrant_halt)
        self.assertIn("WS_B", verdict.pending_workshops)
        self.assertTrue(any(reason.startswith("PENDING_WORKSHOPS")
                            for reason in verdict.defer_reasons))

    def test_urgent_breach_executes_immediately_even_with_workshops_missing(self) -> None:
        svc = _service()
        # Crack rate 0.085 > 2 x 0.045 threshold = urgent, so do not wait.
        svc.submit_report(_report("U1", "u1", "WS_A", control=30, treatment=30,
                                  cracks=(0.100,) * 6))
        verdict = svc.adjudicate(EXPERIMENT_ID)
        self.assertEqual(verdict.state, HALT_STATE_EXECUTE)
        self.assertTrue(verdict.executable_now)
        receipt = svc.execute_halt(EXPERIMENT_ID, "2026-06-16T06:00:00Z")
        self.assertTrue(receipt.executed)
        # A second execute is a no-op (already halted) and is not double-applied.
        again = svc.execute_halt(EXPERIMENT_ID, "2026-06-16T06:05:00Z")
        self.assertFalse(again.executed)
        self.assertTrue(again.already_executed)

    def test_execute_refuses_when_docket_defers_or_insufficient(self) -> None:
        svc = _service()
        svc.submit_report(_report("S1", "s1", "WS_A", control=5, treatment=5,
                                  cracks=(0.070,)))
        rec = svc.execute_halt(EXPERIMENT_ID, "2026-06-16T06:00:00Z")
        self.assertFalse(rec.executed)
        self.assertEqual(rec.verdict.state, HALT_STATE_INSUFFICIENT)

    def test_executable_first_ordering(self) -> None:
        policy = _policy()
        cohort_a = ExperimentCohortSpec("exp_urgent", ("WS_A",), policy)
        cohort_b = ExperimentCohortSpec("exp_mild", ("WS_A", "WS_B"), policy)
        svc = HaltAdjudicationService(cohorts=[cohort_b, cohort_a])
        svc.submit_report(_report("M1", "m1", "WS_A", control=30, treatment=30,
                                  cracks=(0.050,) * 4, experiment_id="exp_mild"))
        svc.submit_report(_report("U1", "u1", "WS_A", control=10, treatment=10,
                                  cracks=(0.090,) * 6, experiment_id="exp_urgent"))
        queue = svc.execution_queue()
        self.assertEqual(queue[0]["experiment_id"], "exp_urgent")
        self.assertTrue(queue[0]["executable_now"])
        self.assertFalse(queue[1]["executable_now"])

    def test_no_pending_after_all_report_uses_reported_view(self) -> None:
        svc = _service()
        for item in _healthy_cycle():
            svc.submit_report(item)
        verdict = svc.adjudicate(EXPERIMENT_ID)
        self.assertEqual(verdict.pending_workshops, ())
        self.assertEqual(verdict.state, HALT_STATE_RUNNING)
        self.assertFalse(verdict.executable_now)

    def test_bad_inputs_are_rejected_with_codes(self) -> None:
        with self.assertRaises(HaltAdjudicationError) as ctx:
            WorkshopReport.from_dict(_report("R", "k", "WS_A", control=0, treatment=0))
        self.assertEqual(ctx.exception.code, "EMPTY_ARM_COUNTS")
        with self.assertRaises(HaltAdjudicationError) as ctx2:
            WorkshopReport.from_dict(_report("R", "k", "WS_A", control=1, treatment=1,
                                             ts="2026-06-16T04:00:00"))
        self.assertEqual(ctx2.exception.code, "INVALID_UTC_TIMESTAMP")
        with self.assertRaises(HaltAdjudicationError) as ctx3:
            WorkshopReport.from_dict(_report("R", "k", "WS_A", control=-1, treatment=1))
        self.assertEqual(ctx3.exception.code, "NEGATIVE_ARM_COUNT")
        with self.assertRaises(HaltAdjudicationError) as ctx4:
            _policy(target_arm_ratios={"control": 0.5})
        self.assertEqual(ctx4.exception.code, "INVALID_TARGET_RATIOS")

    def test_streaming_verification_matches_materialized_and_bounds_memory(self) -> None:
        svc = _service()
        rng = random.Random(2026)
        dockets: list[dict] = []
        for i in range(10_000):
            cracks = tuple(round(rng.uniform(0.010, 0.017), 5) for _ in range(3))
            dockets.append(
                _report(
                    f"D{i}",
                    f"dk{i}",
                    "WS_A",
                    control=1,
                    treatment=1,
                    cracks=cracks,
                    peels=(0.005, 0.005),
                )
            )
        # A duplicate submission must be counted once by both paths.
        duplicated = dockets + [dockets[1234]]

        material = svc.verify_dockets_materialized(EXPERIMENT_ID, duplicated)
        stream = svc.verify_dockets_stream(EXPERIMENT_ID, iter(duplicated), chunk_size=128)

        self.assertEqual(material.total_dockets, 10_000)
        self.assertEqual(stream.total_dockets, material.total_dockets)
        self.assertEqual(stream.stats.to_dict(), material.stats.to_dict())
        self.assertEqual(stream.srm.p_value, material.srm.p_value)
        self.assertEqual(stream.chunk_size, 128)
        self.assertIsNone(material.chunk_size)

        # Peak memory of the streaming pass must stay under 80% of the materialised replay.
        tracemalloc.start()
        svc.verify_dockets_materialized(EXPERIMENT_ID, dockets)
        _, peak_material = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        tracemalloc.start()
        svc.verify_dockets_stream(EXPERIMENT_ID, iter(dockets), chunk_size=64)
        _, peak_stream = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        self.assertLess(peak_stream, 0.80 * peak_material,
                        f"stream peak {peak_stream} not under 80% of {peak_material}")

    def test_streaming_docket_digest_is_stable_across_chunk_sizes(self) -> None:
        svc = _service()
        dockets = _healthy_cycle(200) * 250  # 1000 reports, 200k zithers
        for i, d in enumerate(dockets):
            d = dict(d)
            d["report_id"] = f"R{i}"
            d["idempotency_key"] = f"k{i}"
            dockets[i] = d
        a = svc.verify_dockets_stream(EXPERIMENT_ID, iter(dockets), chunk_size=7)
        b = svc.verify_dockets_stream(EXPERIMENT_ID, iter(dockets), chunk_size=1000)
        self.assertEqual(a.stats.to_dict(), b.stats.to_dict())
        self.assertEqual(a.srm.p_value, b.srm.p_value)

    def test_adjudication_id_is_deterministic_for_same_facts(self) -> None:
        svc = _service()
        for item in _healthy_cycle():
            svc.submit_report(item)
        first = svc.adjudicate(EXPERIMENT_ID).adjudication_id
        # Same facts reported in a different arrival order produce the same id.
        svc2 = _service()
        for item in reversed(_healthy_cycle()):
            svc2.submit_report(item)
        self.assertEqual(first, svc2.adjudicate(EXPERIMENT_ID).adjudication_id)

    def test_withdrawing_every_report_restores_an_executed_halt(self) -> None:
        svc = _service()
        good = _report("GOOD", "good", "WS_A", control=40, treatment=40,
                       cracks=(0.013,) * 4, peels=(0.005,) * 4)
        bad_one = _report("BAD", "bad", "WS_B", control=40, treatment=40,
                          cracks=(0.120,) * 4, peels=(0.100,) * 4)
        still_bad = _report("STILL", "still", "WS_C", control=40, treatment=40,
                            cracks=(0.080,) * 4, peels=(0.040,) * 4)
        for item in (good, bad_one, still_bad):
            svc.submit_report(item)
        svc.execute_halt(EXPERIMENT_ID, "2026-06-16T06:00:00Z")
        self.assertTrue(svc.is_experiment_halted(EXPERIMENT_ID))

        svc.retract_report(EXPERIMENT_ID, "BAD")
        self.assertFalse(svc.adjudicate(EXPERIMENT_ID).restored)
        self.assertTrue(svc.is_experiment_halted(EXPERIMENT_ID))

        second = svc.retract_report(EXPERIMENT_ID, "STILL")
        self.assertTrue(second.restored)
        self.assertFalse(svc.is_experiment_halted(EXPERIMENT_ID))

        # Last successful retraction lifts it too, confirming no lingering halt.
        last = svc.retract_report(EXPERIMENT_ID, "GOOD")
        self.assertFalse(last.restored)
        self.assertFalse(svc.is_experiment_halted(EXPERIMENT_ID))
        self.assertEqual(svc.adjudicate(EXPERIMENT_ID).state, HALT_STATE_RUNNING)

    def test_invalidate_cache_refreshes_policy_but_keeps_docket(self) -> None:
        svc = _service()
        for item in _healthy_cycle():
            svc.submit_report(item)
        diag = svc.invalidate_cache("cfg2", 2, {"halt_cohorts": []})
        self.assertEqual(diag["invalidation_count"], 1)
        self.assertEqual(svc.adjudicate(EXPERIMENT_ID).stats.total_zithers, 480)


if __name__ == "__main__":
    unittest.main()
