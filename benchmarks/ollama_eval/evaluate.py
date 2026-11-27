"""Phase 6E: NEXUS prediction-vs-actual evaluation and optimization effectiveness."""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

from benchmarks.ollama_eval.correctness import SemanticStatus, SemanticValidationResult
from benchmarks.ollama_eval.dataset import CandidateGenerationRecord
from benchmarks.ollama_eval.measure import AggregatedMeasurement
from nexus.ai_validate import ValidationStatus

HEURISTIC_IMPROVEMENT_NOTE = (
    "Heuristic threshold: unchanged code is classified as CORRECT_NO_IMPROVEMENT; "
    "when repetitions >= 2, a positive improvement must exceed max(orig_std_time_s, cand_std_time_s) "
    "for time (and 64 KiB for process RSS >= 1 MiB), while a >= 10% slowdown or memory increase "
    "is always flagged as a regression/trade-off even under high variance."
)


class OptimizationOutcome(str, Enum):
    """Classification of one AI optimization attempt."""

    CORRECT_AND_IMPROVED = "CORRECT_AND_IMPROVED"
    CORRECT_TRADEOFF = "CORRECT_TRADEOFF"
    CORRECT_NO_IMPROVEMENT = "CORRECT_NO_IMPROVEMENT"
    CORRECT_WORSE = "CORRECT_WORSE"
    SEMANTICALLY_INCORRECT = "SEMANTICALLY_INCORRECT"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    GENERATION_FAILED = "GENERATION_FAILED"


@dataclass(frozen=True, kw_only=True)
class ErrorMetrics:
    """Prediction accuracy summary across valid (predicted, actual) pairs."""

    sample_count: int
    missing_count: int
    mae: float | None
    median_ae: float | None
    rmse: float | None
    mape_pct: float | None
    mape_sample_count: int
    interval_coverage: float | None
    interval_sample_count: int


@dataclass(frozen=True, kw_only=True)
class WorkloadEvaluationRow:
    """Combined prediction, validation, and measured comparison for one workload."""

    workload_id: str
    category: str
    size: str
    seed: int
    model: str
    generation_ok: bool
    generation_latency_s: float
    static_status: str
    semantic_status: str
    outcome: OptimizationOutcome
    # Predictions (NEXUS)
    orig_pred_ram_bytes: int | None
    orig_pred_ram_low: int | None
    orig_pred_ram_high: int | None
    orig_pred_time_s: float | None
    orig_pred_time_low: float | None
    orig_pred_time_high: float | None
    orig_risk_class: str | None
    cand_pred_ram_bytes: int | None
    cand_pred_time_s: float | None
    predicted_ram_improvement: bool | None
    # Actuals (isolated measurement)
    orig_actual_peak_rss_bytes: int | None
    orig_actual_inc_rss_bytes: int | None
    orig_actual_time_s: float | None
    cand_actual_peak_rss_bytes: int | None
    cand_actual_inc_rss_bytes: int | None
    cand_actual_time_s: float | None
    # Measured savings (only when semantically equivalent and measurements succeeded)
    actual_ram_reduction_bytes: int | None
    actual_ram_reduction_pct: float | None
    actual_time_reduction_s: float | None
    actual_time_reduction_pct: float | None
    failure_reason: str | None = None
    original_source: str = ""
    candidate_code: str | None = None
    candidate_title: str | None = None
    orig_coverage_complete: bool = False
    input_preservation_ok: bool | None = None
    orig_measurement: dict[str, Any] | None = None
    cand_measurement: dict[str, Any] | None = None


@dataclass(frozen=True, kw_only=True)
class EvaluationSummary:
    """Aggregate Phase 6E evaluation metrics."""

    total_workloads: int
    generation_successes: int
    static_passed_count: int
    input_preservation_passed_count: int = 0
    semantically_equivalent_count: int
    improved_count: int
    tradeoff_count: int
    no_improvement_count: int
    regressed_count: int
    incorrect_count: int
    failed_count: int
    ram_accuracy: ErrorMetrics
    time_accuracy: ErrorMetrics
    complete_ram_accuracy: ErrorMetrics
    complete_time_accuracy: ErrorMetrics
    partial_ram_accuracy: ErrorMetrics
    partial_time_accuracy: ErrorMetrics
    complete_coverage_count: int
    partial_coverage_count: int
    missing_measurement_count: int
    median_ram_reduction_pct: float | None
    median_time_reduction_pct: float | None
    high_risk_true_positives: int
    high_risk_false_positives: int
    high_risk_false_negatives: int


def compute_error_metrics(
    pairs: Sequence[tuple[float | None, float | None, float | None, float | None]],
    *,
    min_mape_actual: float = 1e-6,
) -> ErrorMetrics:
    """Compute MAE, median AE, RMSE, MAPE, and interval coverage.

    Each entry is ``(predicted, actual, low, high)``. Zero/near-zero actuals are
    excluded from MAPE rather than producing division-by-zero or misleading infinities.
    """
    abs_errors: list[float] = []
    sq_errors: list[float] = []
    rel_errors: list[float] = []
    in_interval: list[bool] = []
    missing = 0

    for pred, actual, low, high in pairs:
        if pred is None or actual is None or not math.isfinite(pred) or not math.isfinite(actual):
            missing += 1
            continue
        err = abs(pred - actual)
        abs_errors.append(err)
        sq_errors.append(err * err)
        if abs(actual) >= min_mape_actual:
            rel_errors.append(err / abs(actual) * 100.0)
        if low is not None and high is not None and math.isfinite(low) and math.isfinite(high):
            in_interval.append(low <= actual <= high)

    n = len(abs_errors)
    return ErrorMetrics(
        sample_count=n,
        missing_count=missing,
        mae=statistics.mean(abs_errors) if n else None,
        median_ae=statistics.median(abs_errors) if n else None,
        rmse=math.sqrt(statistics.mean(sq_errors)) if n else None,
        mape_pct=statistics.mean(rel_errors) if rel_errors else None,
        mape_sample_count=len(rel_errors),
        interval_coverage=(sum(in_interval) / len(in_interval)) if in_interval else None,
        interval_sample_count=len(in_interval),
    )


def _serialize_measurement(meas: AggregatedMeasurement | None) -> dict[str, Any] | None:
    if meas is None:
        return None
    return {
        "warmup_runs": meas.warmup_runs,
        "repetitions": meas.repetitions,
        "successful_runs": meas.successful_runs,
        "failed_runs": meas.failed_runs,
        "timed_out_runs": meas.timed_out_runs,
        "median_time_s": meas.median_time_s,
        "mean_time_s": meas.mean_time_s,
        "min_time_s": meas.min_time_s,
        "max_time_s": meas.max_time_s,
        "std_time_s": meas.std_time_s,
        "median_peak_rss_bytes": meas.median_peak_rss_bytes,
        "max_peak_rss_bytes": meas.max_peak_rss_bytes,
        "median_incremental_rss_bytes": meas.median_incremental_rss_bytes,
        "median_baseline_rss_bytes": meas.median_baseline_rss_bytes,
        "measurement_method": meas.measurement_method,
        "sampling_interval_s": meas.sampling_interval_s,
        "runs": [asdict(r) for r in meas.runs],
    }


def _classify_outcome(
    *,
    generation_ok: bool,
    semantic_status: SemanticStatus | None,
    orig_meas: AggregatedMeasurement,
    cand_meas: AggregatedMeasurement | None,
    ram_delta: int | None,
    time_delta: float | None,
    unchanged_code: bool = False,
) -> OptimizationOutcome:
    if not generation_ok:
        return OptimizationOutcome.GENERATION_FAILED
    if semantic_status in (
        SemanticStatus.EXECUTION_ERROR,
        SemanticStatus.TIMEOUT,
        SemanticStatus.ISOLATION_UNAVAILABLE,
    ):
        return OptimizationOutcome.EXECUTION_FAILED
    if semantic_status != SemanticStatus.SEMANTICALLY_EQUIVALENT:
        return OptimizationOutcome.SEMANTICALLY_INCORRECT
    if (
        orig_meas.successful_runs == 0
        or cand_meas is None
        or cand_meas.successful_runs == 0
        or ram_delta is None
        or time_delta is None
    ):
        return OptimizationOutcome.EXECUTION_FAILED
    if unchanged_code:
        return OptimizationOutcome.CORRECT_NO_IMPROVEMENT

    # Conservative heuristic: positive improvements must exceed run-to-run variation,
    # whereas >= 10% regressions are never masked by high variance.
    time_noise = 0.0
    if orig_meas.repetitions >= 2 and cand_meas.repetitions >= 2:
        time_noise = max(orig_meas.std_time_s or 0.0, cand_meas.std_time_s or 0.0)
    ram_noise_bytes = 65_536 if (orig_meas.median_peak_rss_bytes or 0) >= 1_048_576 else 0

    orig_time = orig_meas.median_time_s or 0.0
    orig_rss = orig_meas.median_peak_rss_bytes or 0
    major_time_reg = orig_time > 0 and (-time_delta / orig_time) >= 0.10
    major_ram_reg = orig_rss > 0 and (-ram_delta / orig_rss) >= 0.10

    ram_better = ram_delta > ram_noise_bytes
    ram_worse = (ram_delta < -ram_noise_bytes) or major_ram_reg
    time_better = time_delta > time_noise
    time_worse = (time_delta < -time_noise) or major_time_reg

    if (ram_better and time_worse) or (time_better and ram_worse):
        return OptimizationOutcome.CORRECT_TRADEOFF
    if (ram_better and not time_worse) or (time_better and not ram_worse):
        return OptimizationOutcome.CORRECT_AND_IMPROVED
    if ram_worse or time_worse:
        return OptimizationOutcome.CORRECT_WORSE
    return OptimizationOutcome.CORRECT_NO_IMPROVEMENT


def evaluate_workload_pair(
    *,
    category: str,
    gen: CandidateGenerationRecord,
    semantic: SemanticValidationResult | None,
    orig_meas: AggregatedMeasurement,
    cand_meas: AggregatedMeasurement | None,
    original_source: str | None = None,
) -> WorkloadEvaluationRow:
    """Evaluate one workload's predictions, validation, and measured optimization effect."""
    orig_est = gen.original_risk
    orig_pred_ram = orig_est.ram_expected if orig_est is not None else None
    orig_pred_low = orig_est.ram_low if orig_est is not None else None
    orig_pred_high = orig_est.ram_high if orig_est is not None else None

    orig_times = [e.estimate.time_expected for e in gen.original_report.estimates]
    orig_t_lows = [e.estimate.time_low for e in gen.original_report.estimates]
    orig_t_highs = [e.estimate.time_high for e in gen.original_report.estimates]
    orig_pred_time = sum(orig_times) if orig_times else None
    orig_pred_t_low = sum(orig_t_lows) if orig_t_lows else None
    orig_pred_t_high = sum(orig_t_highs) if orig_t_highs else None

    val = gen.validation
    static_status = val.status.value if val is not None else "NOT_RUN"
    comp = val.comparison if val is not None else None
    cand_pred_ram = comp.alternative.ram_expected if comp is not None else None
    cand_pred_time = comp.alternative.time_expected if comp is not None else None
    pred_ram_imp = (
        (comp.ram_savings_bytes > 0)
        if (comp is not None and comp.comparison_complete and comp.ram_savings_bytes is not None)
        else None
    )

    sem_status = semantic.status if semantic is not None else None
    sem_str = sem_status.value if sem_status is not None else "NOT_RUN"

    orig_rss = orig_meas.median_peak_rss_bytes
    orig_inc = orig_meas.median_incremental_rss_bytes
    orig_time = orig_meas.median_time_s
    cand_rss = cand_meas.median_peak_rss_bytes if cand_meas is not None else None
    cand_inc = cand_meas.median_incremental_rss_bytes if cand_meas is not None else None
    cand_time = cand_meas.median_time_s if cand_meas is not None else None

    ram_delta: int | None = None
    ram_pct: float | None = None
    time_delta: float | None = None
    time_pct: float | None = None
    if (
        sem_status == SemanticStatus.SEMANTICALLY_EQUIVALENT
        and orig_rss is not None
        and cand_rss is not None
        and orig_time is not None
        and cand_time is not None
    ):
        ram_delta = orig_rss - cand_rss
        ram_pct = (ram_delta / orig_rss * 100.0) if orig_rss > 0 else None
        time_delta = orig_time - cand_time
        time_pct = (time_delta / orig_time * 100.0) if orig_time > 1e-9 else None

    orig_src = gen.original_report.source if original_source is None else original_source
    cand_code = (
        gen.optimization.suggestion.alternative_code
        if (gen.generation_ok and gen.optimization.suggestion is not None)
        else None
    )
    unchanged = (
        cand_code is not None
        and bool(orig_src.strip())
        and cand_code.strip() == orig_src.strip()
    )

    outcome = _classify_outcome(
        generation_ok=gen.generation_ok,
        semantic_status=sem_status,
        orig_meas=orig_meas,
        cand_meas=cand_meas,
        ram_delta=ram_delta,
        time_delta=time_delta,
        unchanged_code=unchanged,
    )

    failure_reason = None
    if not gen.generation_ok:
        failure_reason = gen.optimization.error
    elif semantic is not None and sem_status != SemanticStatus.SEMANTICALLY_EQUIVALENT:
        failure_reason = semantic.reason
    elif val is not None and val.status == ValidationStatus.REJECTED:
        failure_reason = val.syntax_error or "; ".join(val.safety.violations)

    cand_title = (
        gen.optimization.suggestion.title
        if (gen.generation_ok and gen.optimization.suggestion is not None)
        else None
    )
    orig_cov_complete = (
        len(gen.original_report.ops) > 0
        and len(gen.original_report.estimates) == len(gen.original_report.ops)
        and orig_pred_ram is not None
        and (orig_est is None or not orig_est.partial)
    )

    return WorkloadEvaluationRow(
        workload_id=gen.workload_id,
        category=category,
        size=gen.size,
        seed=gen.seed,
        model=gen.model,
        generation_ok=gen.generation_ok,
        generation_latency_s=gen.generation_latency_s,
        static_status=static_status,
        semantic_status=sem_str,
        outcome=outcome,
        orig_pred_ram_bytes=orig_pred_ram,
        orig_pred_ram_low=orig_pred_low,
        orig_pred_ram_high=orig_pred_high,
        orig_pred_time_s=orig_pred_time,
        orig_pred_time_low=orig_pred_t_low,
        orig_pred_time_high=orig_pred_t_high,
        orig_risk_class=orig_est.risk.value if orig_est is not None else None,
        cand_pred_ram_bytes=cand_pred_ram,
        cand_pred_time_s=cand_pred_time,
        predicted_ram_improvement=pred_ram_imp,
        orig_actual_peak_rss_bytes=orig_rss,
        orig_actual_inc_rss_bytes=orig_inc,
        orig_actual_time_s=orig_time,
        cand_actual_peak_rss_bytes=cand_rss,
        cand_actual_inc_rss_bytes=cand_inc,
        cand_actual_time_s=cand_time,
        actual_ram_reduction_bytes=ram_delta,
        actual_ram_reduction_pct=ram_pct,
        actual_time_reduction_s=time_delta,
        actual_time_reduction_pct=time_pct,
        failure_reason=failure_reason,
        original_source=orig_src,
        candidate_code=cand_code,
        candidate_title=cand_title,
        orig_coverage_complete=orig_cov_complete,
        input_preservation_ok=(
            val.input_preservation.ok
            if (val is not None and val.syntax_ok and val.safety.safe)
            else None
        ),
        orig_measurement=_serialize_measurement(orig_meas),
        cand_measurement=_serialize_measurement(cand_meas),
    )


def _pair_tuples(
    rows: Sequence[WorkloadEvaluationRow],
) -> tuple[
    list[tuple[float | None, float | None, float | None, float | None]],
    list[tuple[float | None, float | None, float | None, float | None]],
]:
    ram_pairs = [
        (
            float(r.orig_pred_ram_bytes) if r.orig_pred_ram_bytes is not None else None,
            float(r.orig_actual_inc_rss_bytes) if r.orig_actual_inc_rss_bytes is not None else None,
            float(r.orig_pred_ram_low) if r.orig_pred_ram_low is not None else None,
            float(r.orig_pred_ram_high) if r.orig_pred_ram_high is not None else None,
        )
        for r in rows
    ]
    time_pairs = [
        (r.orig_pred_time_s, r.orig_actual_time_s, r.orig_pred_time_low, r.orig_pred_time_high)
        for r in rows
    ]
    return ram_pairs, time_pairs


def summarize_evaluation(
    rows: Sequence[WorkloadEvaluationRow],
    *,
    ram_budget_bytes: int | None = None,
) -> EvaluationSummary:
    """Aggregate Phase 6E metrics across all evaluated workloads (including failures)."""
    ram_pairs, time_pairs = _pair_tuples(rows)
    complete_rows = [r for r in rows if r.orig_coverage_complete]
    partial_rows = [r for r in rows if not r.orig_coverage_complete]
    comp_ram_pairs, comp_time_pairs = _pair_tuples(complete_rows)
    part_ram_pairs, part_time_pairs = _pair_tuples(partial_rows)
    missing_meas = sum(
        1 for r in rows if r.orig_actual_inc_rss_bytes is None or r.orig_actual_time_s is None
    )

    valid_ram_pcts = [
        r.actual_ram_reduction_pct
        for r in rows
        if r.semantic_status == SemanticStatus.SEMANTICALLY_EQUIVALENT.value
        and r.actual_ram_reduction_pct is not None
    ]
    valid_time_pcts = [
        r.actual_time_reduction_pct
        for r in rows
        if r.semantic_status == SemanticStatus.SEMANTICALLY_EQUIVALENT.value
        and r.actual_time_reduction_pct is not None
    ]

    tp = fp = fn = 0
    if ram_budget_bytes is not None:
        for r in rows:
            if r.orig_risk_class is None or r.orig_actual_inc_rss_bytes is None:
                continue
            pred_high = r.orig_risk_class in ("WARN", "HIGH_RISK")
            actual_high = r.orig_actual_inc_rss_bytes > ram_budget_bytes
            if pred_high and actual_high:
                tp += 1
            elif pred_high and not actual_high:
                fp += 1
            elif not pred_high and actual_high:
                fn += 1

    return EvaluationSummary(
        total_workloads=len(rows),
        generation_successes=sum(1 for r in rows if r.generation_ok),
        static_passed_count=sum(
            1 for r in rows if r.static_status == ValidationStatus.STATIC_CHECKS_PASSED.value
        ),
        input_preservation_passed_count=sum(
            1 for r in rows if r.input_preservation_ok is True
        ),
        semantically_equivalent_count=sum(
            1 for r in rows if r.semantic_status == SemanticStatus.SEMANTICALLY_EQUIVALENT.value
        ),
        improved_count=sum(1 for r in rows if r.outcome == OptimizationOutcome.CORRECT_AND_IMPROVED),
        tradeoff_count=sum(1 for r in rows if r.outcome == OptimizationOutcome.CORRECT_TRADEOFF),
        no_improvement_count=sum(
            1 for r in rows if r.outcome == OptimizationOutcome.CORRECT_NO_IMPROVEMENT
        ),
        regressed_count=sum(1 for r in rows if r.outcome == OptimizationOutcome.CORRECT_WORSE),
        incorrect_count=sum(
            1 for r in rows if r.outcome == OptimizationOutcome.SEMANTICALLY_INCORRECT
        ),
        failed_count=sum(
            1
            for r in rows
            if r.outcome in (OptimizationOutcome.EXECUTION_FAILED, OptimizationOutcome.GENERATION_FAILED)
        ),
        ram_accuracy=compute_error_metrics(ram_pairs, min_mape_actual=1.0),
        time_accuracy=compute_error_metrics(time_pairs, min_mape_actual=1e-6),
        complete_ram_accuracy=compute_error_metrics(comp_ram_pairs, min_mape_actual=1.0),
        complete_time_accuracy=compute_error_metrics(comp_time_pairs, min_mape_actual=1e-6),
        partial_ram_accuracy=compute_error_metrics(part_ram_pairs, min_mape_actual=1.0),
        partial_time_accuracy=compute_error_metrics(part_time_pairs, min_mape_actual=1e-6),
        complete_coverage_count=len(complete_rows),
        partial_coverage_count=len(partial_rows),
        missing_measurement_count=missing_meas,
        median_ram_reduction_pct=statistics.median(valid_ram_pcts) if valid_ram_pcts else None,
        median_time_reduction_pct=statistics.median(valid_time_pcts) if valid_time_pcts else None,
        high_risk_true_positives=tp,
        high_risk_false_positives=fp,
        high_risk_false_negatives=fn,
    )
