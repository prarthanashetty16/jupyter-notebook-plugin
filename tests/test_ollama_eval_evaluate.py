"""Tests for Phase 6E: prediction accuracy metrics and optimization effectiveness."""

from __future__ import annotations

import math

from benchmarks.ollama_eval.correctness import SemanticStatus, SemanticValidationResult
from benchmarks.ollama_eval.dataset import CandidateGenerationRecord
from benchmarks.ollama_eval.evaluate import (
    OptimizationOutcome,
    compute_error_metrics,
    evaluate_workload_pair,
    summarize_evaluation,
)
from benchmarks.ollama_eval.measure import AggregatedMeasurement
from nexus.ai_optimize import OptimizationResult, OptimizationSuggestion
from nexus.pipeline import CellReport
from nexus.risk import RiskClass, RiskReport


def _agg(workload_id: str, role: str, rss: int | None, inc: int | None, t: float | None, ok: int = 3) -> AggregatedMeasurement:
    return AggregatedMeasurement(
        workload_id=workload_id,
        role=role,
        size="small",
        seed=1,
        warmup_runs=1,
        repetitions=3,
        successful_runs=ok,
        failed_runs=3 - ok,
        timed_out_runs=0,
        median_time_s=t,
        min_time_s=t,
        max_time_s=t,
        mean_time_s=t,
        std_time_s=0.0,
        median_peak_rss_bytes=rss,
        max_peak_rss_bytes=rss,
        median_incremental_rss_bytes=inc,
        measurement_method="psutil_interval_sampling+os_peak",
        sampling_interval_s=0.01,
        sampling_limitation="sampled",
        runs=(),
        environment={},
    )


def _gen(workload_id: str, ok: bool = True, pred_ram: int = 1000) -> CandidateGenerationRecord:
    return CandidateGenerationRecord(
        workload_id=workload_id,
        size="small",
        seed=1,
        model="qwen2.5-coder:7b",
        prompt_version="phase6-v1",
        generation_ok=ok,
        generation_latency_s=0.5,
        original_report=CellReport(),
        original_risk=RiskReport(
            risk=RiskClass.OK,
            reason="ok",
            ram_low=500,
            ram_expected=pred_ram,
            ram_high=2000,
        ),
        optimization=OptimizationResult(
            ok=ok,
            suggestion=(
                OptimizationSuggestion(
                    title="t",
                    alternative_code="x = 1",
                    rationale=("r",),
                    assumptions=(),
                    tradeoffs=(),
                    snapshot_id="s1",
                    model="qwen2.5-coder:7b",
                )
                if ok
                else None
            ),
            error=None if ok else "conn err",
        ),
    )


def test_compute_error_metrics_handles_zeros_and_missing() -> None:
    metrics = compute_error_metrics(
        [
            (100.0, 100.0, 50.0, 150.0),
            (200.0, 100.0, 150.0, 250.0),
            (50.0, 0.0, 0.0, 100.0),  # zero actual excluded from MAPE
            (None, 100.0, None, None),
        ],
        min_mape_actual=1.0,
    )
    assert metrics.sample_count == 3
    assert metrics.missing_count == 1
    assert math.isclose(metrics.mae or 0.0, 50.0)
    assert math.isclose(metrics.median_ae or 0.0, 50.0)
    assert metrics.mape_sample_count == 2
    assert math.isclose(metrics.mape_pct or 0.0, 50.0)
    assert metrics.interval_sample_count == 3
    assert math.isclose(metrics.interval_coverage or 0.0, 2.0 / 3.0)


def test_evaluate_classifies_improved_tradeoff_incorrect_and_failed() -> None:
    sem_ok = SemanticValidationResult(
        status=SemanticStatus.SEMANTICALLY_EQUIVALENT,
        reason="ok",
        workload_id="w1",
        size="small",
        seed=1,
        original_ok=True,
        candidate_ok=True,
    )
    sem_bad = SemanticValidationResult(
        status=SemanticStatus.SEMANTIC_MISMATCH,
        reason="diff",
        workload_id="w3",
        size="small",
        seed=1,
        original_ok=True,
        candidate_ok=True,
    )

    row_imp = evaluate_workload_pair(
        category="copy",
        gen=_gen("w1", ok=True),
        semantic=sem_ok,
        orig_meas=_agg("w1", "original", 1000, 500, 1.0),
        cand_meas=_agg("w1", "candidate", 800, 300, 0.8),
    )
    assert row_imp.outcome == OptimizationOutcome.CORRECT_AND_IMPROVED
    assert row_imp.actual_ram_reduction_bytes == 200

    row_tradeoff = evaluate_workload_pair(
        category="copy",
        gen=_gen("w2", ok=True),
        semantic=sem_ok,
        orig_meas=_agg("w2", "original", 1000, 500, 1.0),
        cand_meas=_agg("w2", "candidate", 800, 300, 1.5),
    )
    assert row_tradeoff.outcome == OptimizationOutcome.CORRECT_TRADEOFF

    row_incorrect = evaluate_workload_pair(
        category="copy",
        gen=_gen("w3", ok=True),
        semantic=sem_bad,
        orig_meas=_agg("w3", "original", 1000, 500, 1.0),
        cand_meas=_agg("w3", "candidate", 500, 100, 0.2),
    )
    assert row_incorrect.outcome == OptimizationOutcome.SEMANTICALLY_INCORRECT
    assert row_incorrect.actual_ram_reduction_bytes is None  # invalid never counted!

    row_failed = evaluate_workload_pair(
        category="copy",
        gen=_gen("w4", ok=False),
        semantic=None,
        orig_meas=_agg("w4", "original", 1000, 500, 1.0),
        cand_meas=None,
    )
    assert row_failed.outcome == OptimizationOutcome.GENERATION_FAILED

    summary = summarize_evaluation([row_imp, row_tradeoff, row_incorrect, row_failed])
    assert summary.total_workloads == 4
    assert summary.improved_count == 1
    assert summary.tradeoff_count == 1
    assert summary.incorrect_count == 1
    assert summary.failed_count == 1
