from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass
from typing import Any, Iterable, Iterator

from ..crackle_srm_watchdog import (
    CrackleSrmWatchdogService,
    SrmChiSquareResult,
    WelfordTracker,
)
from .contracts import (
    HALT_STATE_DEFER,
    HALT_STATE_EXECUTE,
    HALT_STATE_HALTED,
    HALT_STATE_INSUFFICIENT,
    HALT_STATE_RUNNING,
    BulkVerificationReport,
    ExperimentCohortSpec,
    HaltAdjudicationError,
    HaltExecutionReceipt,
    HaltPolicySpec,
    HaltVerdict,
    MergedSampleStats,
    ReportSubmissionReceipt,
    RetractionReceipt,
    WorkshopReport,
    canonical_json,
    stable_adjudication_id,
)


@dataclass
class _StoredReport:
    report: WorkshopReport
    raw_digest: str
    retracted: bool = False


@dataclass
class _ExperimentBook:
    cohort: ExperimentCohortSpec
    reports: dict[str, _StoredReport]
    idempotency: dict[str, str]
    executed: bool = False
    restore_count: int = 0


def _report_payload_digest(report: WorkshopReport) -> str:
    material = canonical_json(
        {
            "experiment_id": report.experiment_id,
            "workshop_id": report.workshop_id,
            "timestamp_utc": report.timestamp_utc,
            "observed_arm_counts": report.observed_arm_counts,
            "crack_observations": list(report.crack_observations),
            "peel_observations": list(report.peel_observations),
        }
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _idempotency_digest(idempotency_key: str) -> int:
    return int.from_bytes(
        hashlib.sha256(idempotency_key.encode("utf-8")).digest()[:8], "big"
    )


class _Accumulator:
    """Order-independent sufficient statistics shared by docket and streaming paths."""

    __slots__ = ("arm_counts", "total_zithers", "crack", "peel")

    def __init__(self) -> None:
        self.arm_counts: dict[str, int] = {}
        self.total_zithers = 0
        self.crack = WelfordTracker("crack_rate")
        self.peel = WelfordTracker("peel_rate")

    def add_report(self, report: WorkshopReport) -> None:
        for arm_id, count in report.observed_arm_counts.items():
            self.arm_counts[arm_id] = self.arm_counts.get(arm_id, 0) + count
            self.total_zithers += count
        self.crack.update_many(report.crack_observations)
        self.peel.update_many(report.peel_observations)

    def merge_other(self, other: _Accumulator) -> None:
        for arm_id, count in other.arm_counts.items():
            self.arm_counts[arm_id] = self.arm_counts.get(arm_id, 0) + count
        self.total_zithers += other.total_zithers
        self.crack.merge(other.crack)
        self.peel.merge(other.peel)

    def snapshot(self) -> MergedSampleStats:
        crack_snap = self.crack.snapshot()
        peel_snap = self.peel.snapshot()
        has_crack = crack_snap.count > 0
        has_peel = peel_snap.count > 0
        return MergedSampleStats(
            total_zithers=self.total_zithers,
            observed_arm_counts=dict(sorted(self.arm_counts.items())),
            crack_count=crack_snap.count,
            crack_mean=crack_snap.mean if has_crack else None,
            crack_variance=crack_snap.variance if crack_snap.count >= 2 else None,
            peel_count=peel_snap.count,
            peel_mean=peel_snap.mean if has_peel else None,
            peel_variance=peel_snap.variance if peel_snap.count >= 2 else None,
        )


class HaltAdjudicationService:
    """Reviewable halt-adjudication docket for guqin ash-ground experiments.

    Reports arrive out of order and in partial batches from many workshops.  The service
    merges them into one whole-cycle accumulator so arm ratios and rates match a
    full-batch verification regardless of arrival order or split.  Submissions are
    idempotent via ``idempotency_key`` (concurrent timeout retries apply exactly once),
    a retracted mistaken report is excluded on recheck (restoring a falsely halted
    experiment, while still-alerting experiments remain halted), and streaming
    verification keeps peak memory bounded relative to a materialised replay.
    """

    def __init__(
        self,
        cohorts: Iterable[ExperimentCohortSpec] = (),
        watchdog: CrackleSrmWatchdogService | None = None,
    ) -> None:
        self._watchdog = watchdog or CrackleSrmWatchdogService()
        self._books: dict[str, _ExperimentBook] = {}
        self._lock = threading.RLock()
        self._audit: list[dict[str, Any]] = []
        self._invalidation_count = 0
        for cohort in cohorts:
            self.register_cohort(cohort)

    # ------------------------------------------------------------------ registry

    def register_cohort(self, cohort: ExperimentCohortSpec) -> None:
        with self._lock:
            existing = self._books.get(cohort.experiment_id)
            if existing is not None:
                if existing.reports:
                    raise HaltAdjudicationError(
                        "COHORT_ALREADY_SEEDED",
                        f"Cohort '{cohort.experiment_id}' already has reports; cannot re-register",
                    )
                existing.cohort = cohort
                return
            self._books[cohort.experiment_id] = _ExperimentBook(
                cohort=cohort, reports={}, idempotency={}, executed=False
            )

    @classmethod
    def from_snapshot(cls, snapshot: dict[str, Any]) -> HaltAdjudicationService:
        raw_cohorts = snapshot.get("halt_cohorts") or []
        if not isinstance(raw_cohorts, (list, tuple)):
            raise HaltAdjudicationError("INVALID_COHORTS", "halt_cohorts must be a list")
        cohorts = [ExperimentCohortSpec.from_dict(item) for item in raw_cohorts]
        return cls(cohorts=cohorts)

    def invalidate_cache(
        self, new_config_hash: str, version: int, snapshot: dict[str, Any]
    ) -> dict[str, Any]:
        """Refresh cohort policies from a new snapshot while keeping the live docket."""
        raw_cohorts = snapshot.get("halt_cohorts") or []
        if not isinstance(raw_cohorts, (list, tuple)):
            raise HaltAdjudicationError("INVALID_COHORTS", "halt_cohorts must be a list")
        cohorts = [ExperimentCohortSpec.from_dict(item) for item in raw_cohorts]
        with self._lock:
            for cohort in cohorts:
                existing = self._books.get(cohort.experiment_id)
                if existing is not None:
                    existing.cohort = cohort
                else:
                    self._books[cohort.experiment_id] = _ExperimentBook(
                        cohort=cohort, reports={}, idempotency={}, executed=False
                    )
            self._invalidation_count += 1
        return self.cache_diagnostics()

    def cache_diagnostics(self) -> dict[str, Any]:
        with self._lock:
            return {
                "registered_cohorts": sorted(self._books),
                "audit_entries": len(self._audit),
                "invalidation_count": self._invalidation_count,
            }

    @property
    def invalidation_count(self) -> int:
        return self._invalidation_count

    def registered_experiments(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._books))

    def _book(self, experiment_id: str) -> _ExperimentBook:
        book = self._books.get(experiment_id)
        if book is None:
            raise HaltAdjudicationError(
                "UNKNOWN_EXPERIMENT",
                f"Experiment '{experiment_id}' is not registered for halt adjudication",
            )
        return book

    # ---------------------------------------------------------------- submission

    def submit_report(
        self, report: WorkshopReport | dict[str, Any]
    ) -> ReportSubmissionReceipt:
        parsed = (
            report if isinstance(report, WorkshopReport) else WorkshopReport.from_dict(report)
        )
        payload_digest = _report_payload_digest(parsed)
        with self._lock:
            book = self._book(parsed.experiment_id)
            if parsed.workshop_id not in book.cohort.workshops:
                raise HaltAdjudicationError(
                    "WORKSHOP_NOT_IN_ROSTER",
                    f"Workshop '{parsed.workshop_id}' is not listed for experiment "
                    f"'{parsed.experiment_id}'",
                )
            prior_id = book.idempotency.get(parsed.idempotency_key)
            duplicate = False
            if prior_id is not None:
                prior = book.reports.get(prior_id)
                if prior is None or prior.raw_digest != payload_digest:
                    raise HaltAdjudicationError(
                        "IDEMPOTENCY_KEY_REUSE",
                        f"Idempotency key '{parsed.idempotency_key}' was already used with a "
                        "different payload",
                    )
                duplicate = True
                report_id = prior_id
            else:
                if parsed.report_id in book.reports:
                    raise HaltAdjudicationError(
                        "DUPLICATE_REPORT_ID",
                        f"Report id '{parsed.report_id}' already exists for experiment "
                        f"'{parsed.experiment_id}'",
                    )
                report_id = parsed.report_id
                book.reports[report_id] = _StoredReport(
                    report=parsed, raw_digest=payload_digest, retracted=False
                )
                book.idempotency[parsed.idempotency_key] = report_id

            verdict = self._adjudicate_locked(book)
            seq = self._append_audit(
                "HALT_REPORT_SUBMITTED",
                {
                    "experiment_id": parsed.experiment_id,
                    "report_id": report_id,
                    "workshop_id": parsed.workshop_id,
                    "duplicate_ignored": duplicate,
                    "verdict_state": verdict.state,
                    "adjudication_id": verdict.adjudication_id,
                },
                parsed.timestamp_utc,
            )
            return ReportSubmissionReceipt(
                applied=not duplicate,
                duplicate_ignored=duplicate,
                verdict=verdict,
                audit_seq=seq,
            )

    def retract_report(
        self, experiment_id: str, report_id: str, timestamp_utc: str | None = None
    ) -> RetractionReceipt:
        with self._lock:
            book = self._book(experiment_id)
            stored = book.reports.get(report_id)
            if stored is None:
                raise HaltAdjudicationError(
                    "REPORT_NOT_FOUND",
                    f"Report '{report_id}' not found for experiment '{experiment_id}'",
                )
            already = stored.retracted
            if not already:
                stored.retracted = True
            verdict = self._adjudicate_locked(book)
            seq = self._append_audit(
                "HALT_REPORT_RETRACTED" if not already else "HALT_RETRACTION_REPLAYED",
                {
                    "experiment_id": experiment_id,
                    "report_id": report_id,
                    "already_retracted": already,
                    "restored": verdict.restored,
                    "verdict_state": verdict.state,
                    "adjudication_id": verdict.adjudication_id,
                },
                timestamp_utc or stored.report.timestamp_utc,
            )
            return RetractionReceipt(
                report_id=report_id,
                retracted=not already,
                restored=verdict.restored,
                already_retracted=already,
                verdict=verdict,
                audit_seq=seq,
            )

    def execute_halt(
        self, experiment_id: str, timestamp_utc: str, operator: str = "unspecified"
    ) -> HaltExecutionReceipt:
        with self._lock:
            book = self._book(experiment_id)
            verdict = self._adjudicate_locked(book)
            already = book.executed
            executed_now = False
            if verdict.executable_now and not already:
                book.executed = True
                executed_now = True
                verdict = self._adjudicate_locked(book)
            seq = self._append_audit(
                "HALT_EXECUTED" if executed_now else "HALT_EXECUTION_REJECTED",
                {
                    "experiment_id": experiment_id,
                    "executed": executed_now,
                    "already_executed": already,
                    "operator": operator,
                    "state_at_request": verdict.state,
                    "adjudication_id": verdict.adjudication_id,
                },
                timestamp_utc,
            )
            return HaltExecutionReceipt(
                experiment_id=experiment_id,
                executed=executed_now,
                already_executed=already,
                verdict=verdict,
                audit_seq=seq,
            )

    # -------------------------------------------------------------- adjudication

    def adjudicate(self, experiment_id: str) -> HaltVerdict:
        with self._lock:
            return self._adjudicate_locked(self._book(experiment_id))

    def all_verdicts(self) -> list[HaltVerdict]:
        with self._lock:
            return [self._adjudicate_locked(self._books[eid]) for eid in sorted(self._books)]

    def execution_queue(self) -> list[dict[str, Any]]:
        """Order the docket so immediately executable halts come first."""
        verdicts = self.all_verdicts()
        verdicts.sort(
            key=lambda v: (0 if v.executable_now else 1, -v.priority_score, v.experiment_id)
        )
        return [v.to_dict() for v in verdicts]

    def is_experiment_halted(self, experiment_id: str) -> bool:
        """True when an executed halt is in force (pure read, no re-adjudication side effect)."""
        with self._lock:
            book = self._books.get(experiment_id)
            if book is None:
                return False
            return book.executed

    def audit_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._audit]

    def _append_audit(
        self, event_type: str, payload: dict[str, Any], timestamp_utc: str
    ) -> int:
        seq = len(self._audit) + 1
        self._audit.append(
            {
                "seq": seq,
                "event_type": event_type,
                "timestamp_utc": timestamp_utc,
                "payload": payload,
            }
        )
        return seq

    @staticmethod
    def _active_reports(book: _ExperimentBook) -> list[WorkshopReport]:
        return [stored.report for stored in book.reports.values() if not stored.retracted]

    @staticmethod
    def _build_accumulator(reports: Iterable[WorkshopReport]) -> _Accumulator:
        acc = _Accumulator()
        for report in reports:
            acc.add_report(report)
        return acc

    def _adjudicate_locked(self, book: _ExperimentBook) -> HaltVerdict:
        cohort = book.cohort
        policy = cohort.policy
        active = self._active_reports(book)
        retracted = [s.report for s in book.reports.values() if s.retracted]
        stats = self._build_accumulator(active).snapshot()

        reported_workshops = tuple(sorted({r.workshop_id for r in active}))
        pending_workshops = tuple(w for w in cohort.workshops if w not in reported_workshops)

        srm = (
            self._watchdog.evaluate_srm(
                experiment_id=cohort.experiment_id,
                observed_counts=stats.observed_arm_counts,
                target_ratios=policy.target_arm_ratios,
                alpha=policy.srm_alpha,
            )
            if stats.total_zithers > 0
            else self._empty_srm(cohort, policy)
        )

        reasons, srm_decisive, benign = self._evaluate_warrant(
            cohort=cohort, stats=stats, srm=srm, pending_workshops=pending_workshops
        )

        executed_before = book.executed
        restored = False
        executable_now = False

        if stats.total_zithers == 0:
            # Every report has been withdrawn: no live alert evidence remains, so an
            # executed halt is lifted rather than kept on empty data.
            state = HALT_STATE_RUNNING
            reasons = []
            defer_reasons = ["NO_ACTIVE_REPORTS"]
            if executed_before:
                book.executed = False
                book.restore_count += 1
                restored = True
        elif stats.total_zithers < policy.min_observations:
            if executed_before:
                state = HALT_STATE_HALTED
                reasons = []
                defer_reasons: list[str] = [
                    f"INSUFFICIENT_SAMPLES_FOR_RESTORE:{stats.total_zithers}<{policy.min_observations}"
                ]
            else:
                state = HALT_STATE_INSUFFICIENT
                reasons = []
                defer_reasons = [
                    f"INSUFFICIENT_SAMPLES:{stats.total_zithers}<{policy.min_observations}"
                ]
        elif not reasons:
            state = HALT_STATE_RUNNING
            defer_reasons = []
            if executed_before:
                book.executed = False
                book.restore_count += 1
                restored = True
        elif executed_before:
            state = HALT_STATE_HALTED
            defer_reasons = []
        else:
            urgent = self._is_urgent(cohort, stats, srm)
            if pending_workshops and not urgent and not srm_decisive:
                state = HALT_STATE_DEFER
                defer_reasons = [
                    "PENDING_WORKSHOPS:" + ",".join(pending_workshops),
                    "BREACH_NOT_DECISIVE_UNDER_BENIGN_COMPLETION",
                ]
            else:
                state = HALT_STATE_EXECUTE
                executable_now = True
                defer_reasons = []

        executed_now = book.executed
        adjudication_id = stable_adjudication_id(
            experiment_id=cohort.experiment_id,
            policy=policy,
            state=state,
            executed=executed_now,
            halt_reasons=tuple(reasons),
            defer_reasons=tuple(defer_reasons),
            active_reports=[r.to_dict() for r in active],
            retracted_reports=[r.to_dict() for r in retracted],
            stats=stats,
            srm_p_value=srm.p_value,
        )
        return HaltVerdict(
            experiment_id=cohort.experiment_id,
            state=state,
            executable_now=executable_now,
            executed=executed_now,
            warrant_halt=bool(reasons),
            restored=restored,
            halt_reasons=tuple(reasons),
            defer_reasons=tuple(defer_reasons),
            pending_workshops=pending_workshops,
            reported_workshops=reported_workshops,
            active_report_ids=tuple(sorted(r.report_id for r in active)),
            retracted_report_ids=tuple(sorted(r.report_id for r in retracted)),
            stats=stats,
            srm=srm,
            srm_decisive_after_benign_completion=srm_decisive,
            benign_total_zithers=benign[0],
            benign_crack_rate=benign[1],
            benign_peel_rate=benign[2],
            priority_score=self._priority_score(cohort, stats, srm),
            adjudication_id=adjudication_id,
            checked_at_utc=max((r.timestamp_utc for r in active), default=""),
        )

    @staticmethod
    def _empty_srm(
        cohort: ExperimentCohortSpec, policy: HaltPolicySpec
    ) -> SrmChiSquareResult:
        return SrmChiSquareResult(
            experiment_id=cohort.experiment_id,
            total_observations=0,
            degrees_of_freedom=max(1, len(policy.target_arm_ratios) - 1),
            chi2_stat=0.0,
            p_value=1.0,
            alpha=policy.srm_alpha,
            srm_detected=False,
            max_relative_skew=0.0,
            expected_counts={},
            observed_counts={},
        )

    def _evaluate_warrant(
        self,
        cohort: ExperimentCohortSpec,
        stats: MergedSampleStats,
        srm: SrmChiSquareResult,
        pending_workshops: tuple[str, ...],
    ) -> tuple[list[str], bool, tuple[int, float | None, float | None]]:
        """Compute warrant reasons plus the most favourable benign-completion view.

        Missing workshops are assumed to contribute only healthy observations so that a
        halt is only executed early when it survives the best-case dilution.  The benign
        arm counts add missing zithers in exact target-ratio proportions, which never
        makes SRM worse than the reported split.
        """
        policy = cohort.policy
        reasons: list[str] = []
        if stats.crack_mean is not None and stats.crack_mean > policy.max_crack_rate:
            reasons.append(
                f"CRACK_RATE_BREACH:{stats.crack_mean:.6f}>{policy.max_crack_rate:.6f}"
            )
        if stats.peel_mean is not None and stats.peel_mean > policy.max_peel_rate:
            reasons.append(
                f"PEEL_RATE_BREACH:{stats.peel_mean:.6f}>{policy.max_peel_rate:.6f}"
            )
        if srm.srm_detected:
            reasons.append(f"SRM_SKEW_BREACH:p={srm.p_value:.8f}")

        missing = 0
        if policy.expected_total_zithers is not None:
            missing = max(0, policy.expected_total_zithers - stats.total_zithers)
        benign_n = stats.total_zithers + missing

        # The missing workshops are assumed to produce healthy zithers at the same
        # observation cadence as the reported batch, so the aggregate rate dilutes by the
        # ratio of reported to completed zithers (counts and rates stay dimensionally
        # consistent whether each zither yielded one or several crack samples).
        dilution = (stats.total_zithers / benign_n) if benign_n > 0 else 0.0
        benign_crack: float | None = None
        if stats.crack_mean is not None and benign_n > 0:
            benign_crack = stats.crack_mean * dilution
        benign_peel: float | None = None
        if stats.peel_mean is not None and benign_n > 0:
            benign_peel = stats.peel_mean * dilution

        benign_breach = False
        if benign_crack is not None and benign_crack > policy.max_crack_rate:
            benign_breach = True
        if benign_peel is not None and benign_peel > policy.max_peel_rate:
            benign_breach = True

        srm_decisive = srm.srm_detected
        if srm.srm_detected and missing > 0:
            benign_counts = dict(stats.observed_arm_counts)
            for arm_id, ratio in policy.target_arm_ratios.items():
                benign_counts[arm_id] = benign_counts.get(arm_id, 0) + int(
                    round(missing * ratio)
                )
            try:
                benign_srm = self._watchdog.evaluate_srm(
                    experiment_id=cohort.experiment_id,
                    observed_counts=benign_counts,
                    target_ratios=policy.target_arm_ratios,
                    alpha=policy.srm_alpha,
                )
                srm_decisive = benign_srm.srm_detected
            except Exception:  # EMPTY_SRM_OBSERVATIONS and friends
                srm_decisive = False

        if not pending_workshops:
            # Nothing outstanding: the reported view already covers the whole cycle.
            decisive = bool(reasons)
        elif policy.expected_total_zithers is None:
            # Missing workshop volume is unknown, so decisiveness cannot be proven; only
            # an urgent breach may pre-empt the wait.
            decisive = False
        else:
            decisive = benign_breach or srm_decisive
        return reasons, decisive, (benign_n, benign_crack, benign_peel)

    @staticmethod
    def _is_urgent(
        cohort: ExperimentCohortSpec,
        stats: MergedSampleStats,
        srm: SrmChiSquareResult,
    ) -> bool:
        policy = cohort.policy
        if (
            stats.crack_mean is not None
            and stats.crack_mean > policy.max_crack_rate * policy.urgent_breach_multiplier
        ):
            return True
        if (
            stats.peel_mean is not None
            and stats.peel_mean > policy.max_peel_rate * policy.urgent_breach_multiplier
        ):
            return True
        # An overwhelming SRM skew is unmistakable: p-value far below the threshold.
        return bool(srm.srm_detected and srm.p_value < policy.srm_alpha * 1e-3)

    @staticmethod
    def _priority_score(
        cohort: ExperimentCohortSpec,
        stats: MergedSampleStats,
        srm: SrmChiSquareResult,
    ) -> float:
        policy = cohort.policy
        score = 0.0
        if stats.crack_mean is not None:
            score = max(score, stats.crack_mean / policy.max_crack_rate)
        if stats.peel_mean is not None:
            score = max(score, stats.peel_mean / policy.max_peel_rate)
        if srm.srm_detected:
            score += 1.0
        return score

    # ------------------------------------------------------------ stream verify

    def verify_dockets_stream(
        self,
        experiment_id: str,
        dockets: Iterable[dict[str, Any]],
        chunk_size: int = 256,
    ) -> BulkVerificationReport:
        """Verify a large docket stream in fixed-size chunks with bounded peak memory.

        Each chunk is parsed, folded into mergeable Welford accumulators, and discarded
        before the next chunk.  Only a set of 64-bit idempotency digests is retained, so
        peak memory stays below materialising the whole batch.  Duplicate submissions
        are counted exactly once, matching a whole-batch verification.
        """
        if chunk_size <= 0:
            raise HaltAdjudicationError("INVALID_CHUNK_SIZE", "chunk_size must be > 0")
        with self._lock:
            policy = self._book(experiment_id).cohort.policy
        acc = _Accumulator()
        seen: set[int] = set()
        total = 0
        for chunk in self._chunks(dockets, chunk_size):
            for raw in chunk:
                report = WorkshopReport.from_dict(raw)
                if report.experiment_id != experiment_id:
                    raise HaltAdjudicationError(
                        "EXPERIMENT_MISMATCH",
                        f"Docket '{report.report_id}' targets '{report.experiment_id}', "
                        f"expected '{experiment_id}'",
                    )
                digest = _idempotency_digest(report.idempotency_key)
                if digest in seen:
                    continue
                seen.add(digest)
                acc.add_report(report)
                total += 1
        return self._bulk_report(experiment_id, policy, acc, total, chunk_size)

    @staticmethod
    def _chunks(
        stream: Iterable[dict[str, Any]], chunk_size: int
    ) -> Iterator[list[dict[str, Any]]]:
        buffer: list[dict[str, Any]] = []
        for item in stream:
            buffer.append(item)
            if len(buffer) >= chunk_size:
                yield buffer
                buffer = []
        if buffer:
            yield buffer

    def verify_dockets_materialized(
        self, experiment_id: str, dockets: list[dict[str, Any]]
    ) -> BulkVerificationReport:
        """Whole-batch reference verification (materialises every parsed report)."""
        with self._lock:
            policy = self._book(experiment_id).cohort.policy
        parsed: list[WorkshopReport] = []
        seen: set[str] = set()
        for raw in dockets:
            report = WorkshopReport.from_dict(raw)
            if report.experiment_id != experiment_id:
                raise HaltAdjudicationError(
                    "EXPERIMENT_MISMATCH",
                    f"Docket '{report.report_id}' targets '{report.experiment_id}', "
                    f"expected '{experiment_id}'",
                )
            if report.idempotency_key in seen:
                continue
            seen.add(report.idempotency_key)
            parsed.append(report)
        acc = self._build_accumulator(parsed)
        return self._bulk_report(experiment_id, policy, acc, len(parsed), None)

    def _bulk_report(
        self,
        experiment_id: str,
        policy: HaltPolicySpec,
        acc: _Accumulator,
        total: int,
        chunk_size: int | None,
    ) -> BulkVerificationReport:
        stats = acc.snapshot()
        srm: SrmChiSquareResult | None = None
        if stats.total_zithers > 0:
            srm = self._watchdog.evaluate_srm(
                experiment_id=experiment_id,
                observed_counts=stats.observed_arm_counts,
                target_ratios=policy.target_arm_ratios,
                alpha=policy.srm_alpha,
            )
        return BulkVerificationReport(
            experiment_id=experiment_id,
            total_dockets=total,
            stats=stats,
            srm=srm,
            chunk_size=chunk_size,
        )
