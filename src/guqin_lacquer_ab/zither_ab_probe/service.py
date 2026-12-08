from __future__ import annotations

import math
from typing import Any

from .contracts import (
    ProbeAggregateReport,
    ProbeSliceInput,
    ProbeSliceReport,
    ProbeStatusCode,
)


class ZitherAbProbeService:
    """Evaluates artisan recommendation uplift and crack guardrails with explicit empty-slice guards."""

    def evaluate_slice(
        self, slice_input: ProbeSliceInput | dict[str, Any], k: int = 3
    ) -> ProbeSliceReport:
        item = (
            slice_input
            if isinstance(slice_input, ProbeSliceInput)
            else ProbeSliceInput.from_dict(slice_input)
        )
        top_k = max(1, int(k))
        guardrail_ok = item.crack_rate <= item.max_crack_rate

        if not item.relevant_artisans:
            return ProbeSliceReport(
                slice_id=item.slice_id,
                status_code=ProbeStatusCode.EMPTY_RELEVANT_SET,
                k=top_k,
                recall_at_k=None,
                ndcg_at_k=None,
                mean_uplift=self._safe_mean_uplift(item.predicted_artisans, item.uplift_scores),
                positive_hit_count=0,
                guardrail_pass=guardrail_ok,
                warnings=("Relevant artisan ground-truth set is empty; metrics undefined",),
            )

        if not item.predicted_artisans:
            return ProbeSliceReport(
                slice_id=item.slice_id,
                status_code=ProbeStatusCode.EMPTY_PREDICTIONS,
                k=top_k,
                recall_at_k=None,
                ndcg_at_k=None,
                mean_uplift=None,
                positive_hit_count=0,
                guardrail_pass=guardrail_ok,
                warnings=("Predicted artisan candidate list is empty; metrics undefined",),
            )

        preds = item.predicted_artisans[:top_k]
        relevant_set = set(item.relevant_artisans)
        hit_count = sum(1 for aid in preds if aid in relevant_set)

        positive_labels = sum(
            1 for aid in preds if item.outcome_labels.get(aid, 0) > 0
        )
        uplift_vals = [item.uplift_scores[aid] for aid in preds if aid in item.uplift_scores]
        all_non_positive_uplift = bool(uplift_vals) and all(val <= 0.0 for val in uplift_vals)

        if hit_count == 0 and positive_labels == 0 and (not uplift_vals or all_non_positive_uplift):
            return ProbeSliceReport(
                slice_id=item.slice_id,
                status_code=ProbeStatusCode.ALL_NEGATIVE_BUCKET,
                k=top_k,
                recall_at_k=0.0,
                ndcg_at_k=0.0,
                mean_uplift=self._safe_mean_uplift(preds, item.uplift_scores),
                positive_hit_count=0,
                guardrail_pass=guardrail_ok,
                warnings=("Bucket contains zero positive outcomes and non-positive uplift",),
            )

        recall = hit_count / float(len(relevant_set))
        dcg = 0.0
        for rank_idx, aid in enumerate(preds):
            if aid in relevant_set:
                dcg += 1.0 / math.log2(rank_idx + 2.0)

        ideal_hits = min(len(relevant_set), len(preds))
        idcg = sum(1.0 / math.log2(idx + 2.0) for idx in range(ideal_hits))
        ndcg = (dcg / idcg) if idcg > 0.0 else 0.0
        mean_uplift = self._safe_mean_uplift(preds, item.uplift_scores)

        warnings: list[str] = []
        if not guardrail_ok:
            warnings.append(f"Crack rate {item.crack_rate:.4f} exceeded max {item.max_crack_rate:.4f}")

        return ProbeSliceReport(
            slice_id=item.slice_id,
            status_code=ProbeStatusCode.OK,
            k=top_k,
            recall_at_k=recall,
            ndcg_at_k=ndcg,
            mean_uplift=mean_uplift,
            positive_hit_count=hit_count,
            guardrail_pass=guardrail_ok,
            warnings=tuple(warnings),
        )

    def _safe_mean_uplift(
        self, artisans: tuple[str, ...], uplift_scores: dict[str, float]
    ) -> float | None:
        vals = [uplift_scores[aid] for aid in artisans if aid in uplift_scores]
        if not vals:
            return None
        return sum(vals) / float(len(vals))

    def evaluate_suite(
        self, slices: list[ProbeSliceInput | dict[str, Any]], k: int = 3
    ) -> ProbeAggregateReport:
        reports = [self.evaluate_slice(s, k=k) for s in slices]
        status_counts: dict[str, int] = {code.value: 0 for code in ProbeStatusCode}
        for rep in reports:
            status_counts[rep.status_code.value] += 1

        valid_recalls = [r.recall_at_k for r in reports if r.recall_at_k is not None]
        valid_ndcgs = [r.ndcg_at_k for r in reports if r.ndcg_at_k is not None]
        pass_count = sum(1 for r in reports if r.guardrail_pass)
        ok_count = status_counts[ProbeStatusCode.OK.value]
        total = len(reports)

        return ProbeAggregateReport(
            total_slices=total,
            ok_slices=ok_count,
            degenerate_slices=total - ok_count,
            mean_recall_at_k=(sum(valid_recalls) / len(valid_recalls)) if valid_recalls else None,
            mean_ndcg_at_k=(sum(valid_ndcgs) / len(valid_ndcgs)) if valid_ndcgs else None,
            guardrail_pass_rate=(pass_count / total) if total > 0 else 1.0,
            status_counts=status_counts,
            slice_reports=reports,
        )
