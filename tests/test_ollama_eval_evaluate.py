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
from nexus.analyzer import analyze_cell
from nexus.models.base import Estimate
from nexus.pipeline import CellReport, OpEstimate
from nexus.risk import RiskClass, RiskReport


def _agg(
    workload_id: str,
    role: str,
    rss: int | None,
    inc: int | None,
    t: float | None,
    ok: int = 3,
    *,
    reps: int = 3,
    std_t: float = 0.0,
) -> AggregatedMeasurement:
    return AggregatedMeasurement(
        workload_id=workload_id,
        role=role,
        size="small",
        seed=1,
        warmup_runs=1,
        repetitions=reps,
        successful_runs=ok,
        failed_runs=reps - ok,
        timed_out_runs=0,
        median_time_s=t,
        min_time_s=t,
        max_time_s=t,
        mean_time_s=t,
        std_time_s=std_t,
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


def test_separate_complete_and_partial_coverage_accuracy() -> None:
    ops = analyze_cell("result = df.copy()")
    full_report = CellReport(
        ops=ops,
        estimates=[
            OpEstimate(
                op=ops[0],
                model="copy",
                estimate=Estimate(
                    ram_low=400,
                    ram_expected=500,
                    ram_high=600,
                    time_low=0.5,
                    time_expected=1.0,
                    time_high=1.5,
                    confidence=0.9,
                    tier=1,
                ),
            )
        ],
        source="result = df.copy()",
    )
    gen_complete = CandidateGenerationRecord(
        workload_id="w_complete",
        size="small",
        seed=1,
        model="m",
        prompt_version="phase6-v1",
        generation_ok=True,
        generation_latency_s=0.1,
        original_report=full_report,
        original_risk=RiskReport(
            risk=RiskClass.OK,
            reason="ok",
            ram_low=400,
            ram_expected=500,
            ram_high=600,
            partial=False,
        ),
        optimization=OptimizationResult(ok=True),
    )
    gen_partial = _gen("w_partial", ok=True, pred_ram=100)  # empty ops -> partial/UNKNOWN

    r_complete = evaluate_workload_pair(
        category="copy",
        gen=gen_complete,
        semantic=None,
        orig_meas=_agg("w_complete", "original", 1000, 500, 1.0),
        cand_meas=None,
    )
    r_partial = evaluate_workload_pair(
        category="copy",
        gen=gen_partial,
        semantic=None,
        orig_meas=_agg("w_partial", "original", 1000, 900, 2.0),
        cand_meas=None,
    )
    summary = summarize_evaluation([r_complete, r_partial])
    assert summary.complete_coverage_count == 1
    assert summary.partial_coverage_count == 1
    assert summary.complete_ram_accuracy.sample_count == 1
    assert math.isclose(summary.complete_ram_accuracy.mae or 0.0, 0.0)
    assert summary.partial_ram_accuracy.sample_count == 1
    assert math.isclose(summary.partial_ram_accuracy.mae or 0.0, 800.0)


def test_classification_tradeoffs_noise_unchanged_and_regressions() -> None:
    sem_ok = SemanticValidationResult(
        status=SemanticStatus.SEMANTICALLY_EQUIVALENT,
        reason="ok",
        workload_id="w",
        size="medium",
        seed=1,
        original_ok=True,
        candidate_ok=True,
    )

    # 1. RAM savings but major time regression under high std (ol_matmul pattern) -> CORRECT_TRADEOFF
    r_ram_vs_time = evaluate_workload_pair(
        category="matmul",
        gen=_gen("w_matmul"),
        semantic=sem_ok,
        orig_meas=_agg(
            "w_matmul", "original", 93_859_840, 8_000_000, 0.0049, ok=5, reps=5, std_t=0.0074
        ),
        cand_meas=_agg(
            "w_matmul", "candidate", 89_624_576, 4_000_000, 0.0196, ok=5, reps=5, std_t=0.0271
        ),
        original_source="result = a.copy() @ b.copy()",
    )
    assert r_ram_vs_time.outcome == OptimizationOutcome.CORRECT_TRADEOFF

    # 2. Time savings but major RAM regression -> CORRECT_TRADEOFF
    r_time_vs_ram = evaluate_workload_pair(
        category="copy",
        gen=_gen("w_tr"),
        semantic=sem_ok,
        orig_meas=_agg(
            "w_tr", "original", 80_000_000, 2_000_000, 0.010, ok=5, reps=5, std_t=0.0002
        ),
        cand_meas=_agg(
            "w_tr", "candidate", 95_000_000, 17_000_000, 0.002, ok=5, reps=5, std_t=0.0001
        ),
        original_source="result = df.copy()",
    )
    assert r_time_vs_ram.outcome == OptimizationOutcome.CORRECT_TRADEOFF

    # 3. Tiny changes within measurement variation -> CORRECT_NO_IMPROVEMENT
    r_noise = evaluate_workload_pair(
        category="copy",
        gen=_gen("w_noise"),
        semantic=sem_ok,
        orig_meas=_agg(
            "w_noise", "original", 90_000_000, 2_000_000, 0.0100, ok=5, reps=5, std_t=0.0020
        ),
        cand_meas=_agg(
            "w_noise", "candidate", 89_980_000, 1_980_000, 0.0095, ok=5, reps=5, std_t=0.0020
        ),
        original_source="result = df.copy()",
    )
    assert r_noise.outcome == OptimizationOutcome.CORRECT_NO_IMPROVEMENT

    # 4. Unchanged code (ol_astype pattern) -> CORRECT_NO_IMPROVEMENT
    r_unchanged = evaluate_workload_pair(
        category="astype",
        gen=_gen("w_same"),
        semantic=sem_ok,
        orig_meas=_agg(
            "w_same", "original", 93_000_000, 5_000_000, 0.0074, ok=5, reps=5, std_t=0.0003
        ),
        cand_meas=_agg(
            "w_same", "candidate", 92_800_000, 4_800_000, 0.0066, ok=5, reps=5, std_t=0.0001
        ),
        original_source="x = 1",
    )
    assert r_unchanged.outcome == OptimizationOutcome.CORRECT_NO_IMPROVEMENT

    # 5. Semantically correct but slower (no RAM improvement) -> CORRECT_WORSE
    r_slower = evaluate_workload_pair(
        category="copy",
        gen=_gen("w_slow"),
        semantic=sem_ok,
        orig_meas=_agg(
            "w_slow", "original", 90_000_000, 2_000_000, 0.0050, ok=5, reps=5, std_t=0.0002
        ),
        cand_meas=_agg(
            "w_slow", "candidate", 90_000_000, 2_000_000, 0.0080, ok=5, reps=5, std_t=0.0002
        ),
        original_source="result = df.copy()",
    )
    assert r_slower.outcome == OptimizationOutcome.CORRECT_WORSE

    # 6. Genuine improvements in both metrics -> CORRECT_AND_IMPROVED
    r_both = evaluate_workload_pair(
        category="concat",
        gen=_gen("w_both"),
        semantic=sem_ok,
        orig_meas=_agg(
            "w_both", "original", 92_172_288, 5_832_704, 0.0034, ok=5, reps=5, std_t=0.0005
        ),
        cand_meas=_agg(
            "w_both", "candidate", 89_489_408, 3_035_136, 0.0016, ok=5, reps=5, std_t=0.0002
        ),
        original_source="result = pd.concat([df1.copy(), df2.copy()])",
    )
    assert r_both.outcome == OptimizationOutcome.CORRECT_AND_IMPROVED
