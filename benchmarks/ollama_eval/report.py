"""Phase 6F: CSV, JSON, and Markdown evaluation report generators."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from benchmarks.ollama_eval.correctness import WINDOWS_ISOLATION_LIMITATIONS
from benchmarks.ollama_eval.dataset import PROMPT_VERSION, collect_environment_metadata
from benchmarks.ollama_eval.evaluate import EvaluationSummary, WorkloadEvaluationRow
from benchmarks.ollama_eval.measure import SAMPLING_LIMITATION_NOTE

REPORT_SCHEMA_VERSION = "phase6-eval-v1"

CSV_COLUMNS = [
    "workload_id",
    "category",
    "size",
    "seed",
    "model",
    "generation_ok",
    "generation_latency_s",
    "static_status",
    "semantic_status",
    "outcome",
    "orig_pred_ram_bytes",
    "orig_actual_peak_rss_bytes",
    "orig_actual_inc_rss_bytes",
    "orig_pred_time_s",
    "orig_actual_time_s",
    "cand_pred_ram_bytes",
    "cand_actual_peak_rss_bytes",
    "cand_actual_inc_rss_bytes",
    "cand_pred_time_s",
    "cand_actual_time_s",
    "actual_ram_reduction_bytes",
    "actual_ram_reduction_pct",
    "actual_time_reduction_s",
    "actual_time_reduction_pct",
    "failure_reason",
]


def write_csv_report(rows: list[WorkloadEvaluationRow], path: Path) -> Path:
    """Write per-workload evaluation rows to ``results.csv``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            data = asdict(row)
            data["outcome"] = row.outcome.value
            writer.writerow({col: data.get(col) for col in CSV_COLUMNS})
    return path


def write_json_report(
    rows: list[WorkloadEvaluationRow],
    summary: EvaluationSummary,
    *,
    config: dict[str, Any],
    path: Path,
    environment: dict[str, Any] | None = None,
) -> Path:
    """Write versioned machine-readable JSON evaluation report (``phase6-eval-v1``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "prompt_version": PROMPT_VERSION,
        "config": config,
        "environment": environment or collect_environment_metadata(),
        "summary": asdict(summary),
        "workloads": [
            {**asdict(r), "outcome": r.outcome.value}
            for r in rows
        ],
        "limitations": [
            WINDOWS_ISOLATION_LIMITATIONS,
            SAMPLING_LIMITATION_NOTE,
            "Synthetic benchmark workloads do not represent all real-world notebooks.",
            "NEXUS estimates operation allocation; measured peak RSS includes Python/pandas process overhead.",
        ],
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _fmt_pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.1f}%"


def _fmt_num(val: float | None, unit: str = "") -> str:
    if val is None:
        return "n/a"
    return f"{val:,.3f}{unit}" if isinstance(val, float) else f"{val:,}{unit}"


def write_markdown_report(
    rows: list[WorkloadEvaluationRow],
    summary: EvaluationSummary,
    *,
    config: dict[str, Any],
    path: Path,
    environment: dict[str, Any] | None = None,
) -> Path:
    """Write a comprehensive human-readable Markdown evaluation report."""
    path.parent.mkdir(parents=True, exist_ok=True)
    env = environment or collect_environment_metadata()

    lines = [
        "# NEXUS Phase 6 Ollama Optimization Evaluation Report",
        "",
        "## Executive Summary",
        f"- **Model**: `{config.get('model') or '<none/offline>'}`",
        f"- **Size tier**: `{config.get('size')}` | **Repetitions**: {config.get('repetitions')} (warmup: {config.get('warmup_runs')})",
        f"- **Workloads evaluated**: {summary.total_workloads}",
        f"- **Ollama generation successes**: {summary.generation_successes}/{summary.total_workloads}",
        f"- **Static validation passed**: {summary.static_passed_count}/{summary.total_workloads}",
        f"- **Semantically equivalent**: {summary.semantically_equivalent_count}/{summary.total_workloads}",
        f"- **Improved (correct)**: {summary.improved_count} | **Trade-offs**: {summary.tradeoff_count} | **No improvement**: {summary.no_improvement_count} | **Regressed**: {summary.regressed_count}",
        f"- **Incorrect / Failed**: {summary.incorrect_count} mismatched, {summary.failed_count} failed/timed out",
        f"- **Median RAM reduction (valid)**: {_fmt_pct(summary.median_ram_reduction_pct)}",
        f"- **Median time reduction (valid)**: {_fmt_pct(summary.median_time_reduction_pct)}",
        "",
        "## Methodology",
        f"- **Dataset**: 12 deterministic synthetic workloads (`benchmarks.ollama_eval.dataset`, prompt `{PROMPT_VERSION}`).",
        f"- **Isolation**: Separate `python -I` subprocesses with stripped env and temp `cwd`. {WINDOWS_ISOLATION_LIMITATIONS}",
        "- **Correctness**: Type-aware DataFrame/Series/ndarray/scalar comparison with float tolerances.",
        f"- **Measurement**: {SAMPLING_LIMITATION_NOTE}",
        "",
        "## Prediction Accuracy (NEXUS vs. Measured)",
        f"- **Coverage breakdown**: {summary.complete_coverage_count} complete-coverage, "
        f"{summary.partial_coverage_count} partial/UNKNOWN-coverage, "
        f"{summary.missing_measurement_count} missing measurement(s)",
        f"- **Complete-coverage RAM (incremental RSS, n={summary.complete_ram_accuracy.sample_count}, missing={summary.complete_ram_accuracy.missing_count})**: "
        f"MAE={_fmt_num(summary.complete_ram_accuracy.mae, ' B')}, MedianAE={_fmt_num(summary.complete_ram_accuracy.median_ae, ' B')}, "
        f"MAPE={_fmt_pct(summary.complete_ram_accuracy.mape_pct)}, IntervalCoverage={_fmt_pct((summary.complete_ram_accuracy.interval_coverage or 0) * 100 if summary.complete_ram_accuracy.interval_coverage is not None else None)}",
        f"- **Complete-coverage Time (n={summary.complete_time_accuracy.sample_count}, missing={summary.complete_time_accuracy.missing_count})**: "
        f"MAE={_fmt_num(summary.complete_time_accuracy.mae, ' s')}, MedianAE={_fmt_num(summary.complete_time_accuracy.median_ae, ' s')}, "
        f"MAPE={_fmt_pct(summary.complete_time_accuracy.mape_pct)}, IntervalCoverage={_fmt_pct((summary.complete_time_accuracy.interval_coverage or 0) * 100 if summary.complete_time_accuracy.interval_coverage is not None else None)}",
        f"- **Partial/UNKNOWN-coverage RAM (diagnostic only, n={summary.partial_ram_accuracy.sample_count}, missing={summary.partial_ram_accuracy.missing_count})**: "
        f"MAE={_fmt_num(summary.partial_ram_accuracy.mae, ' B')}, MAPE={_fmt_pct(summary.partial_ram_accuracy.mape_pct)}",
        f"- **Partial/UNKNOWN-coverage Time (diagnostic only, n={summary.partial_time_accuracy.sample_count}, missing={summary.partial_time_accuracy.missing_count})**: "
        f"MAE={_fmt_num(summary.partial_time_accuracy.mae, ' s')}, MAPE={_fmt_pct(summary.partial_time_accuracy.mape_pct)}",
        "",
        "## Per-Workload Results",
        "| Workload | Category | Static | Semantic | Outcome | Orig RSS (B) | Cand RSS (B) | RAM Δ% | Time Δ% |",
        "|---|---|---|---|---|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append(
            f"| `{r.workload_id}` | `{r.category}` | `{r.static_status}` | `{r.semantic_status}` | `{r.outcome.value}` | "
            f"{r.orig_actual_peak_rss_bytes if r.orig_actual_peak_rss_bytes is not None else 'n/a'} | "
            f"{r.cand_actual_peak_rss_bytes if r.cand_actual_peak_rss_bytes is not None else 'n/a'} | "
            f"{_fmt_pct(r.actual_ram_reduction_pct)} | {_fmt_pct(r.actual_time_reduction_pct)} |"
        )

    lines.extend(
        [
            "",
            "## Environment",
            f"- Python `{env.get('python_version')}` on `{env.get('os')} {env.get('os_release')}` (`{env.get('machine')}`)",
            f"- pandas `{env.get('pandas_version')}`, NumPy `{env.get('numpy_version')}`",
            "",
            "## Limitations",
            "- Synthetic datasets may not generalize to all real-world notebooks.",
            "- Static AST validation is not a complete Python security sandbox.",
            "- Invalid, failed, or timed-out candidates are excluded from savings metrics.",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
