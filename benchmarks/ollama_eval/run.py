"""Phase 6F: Single CLI entry point for the complete Ollama evaluation pipeline.

Example (Windows PowerShell):
  $env:NEXUS_OLLAMA_ENABLED="true"
  $env:NEXUS_OLLAMA_MODEL="qwen2.5-coder:7b"
  python -m benchmarks.ollama_eval.run --size small --reps 3 --out benchmarks/results/ollama_phase6
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from benchmarks.ollama_eval.correctness import (
    SemanticValidationResult,
    validate_semantic_equivalence,
)
from benchmarks.ollama_eval.dataset import (
    SIZE_TIERS,
    WORKLOADS,
    collect_environment_metadata,
    generate_candidate_for_workload,
    get_workload,
)
from benchmarks.ollama_eval.evaluate import (
    EvaluationSummary,
    WorkloadEvaluationRow,
    evaluate_workload_pair,
    summarize_evaluation,
)
from benchmarks.ollama_eval.measure import (
    DEFAULT_SAMPLE_INTERVAL_S,
    AggregatedMeasurement,
    measure_workload,
)
from benchmarks.ollama_eval.report import write_csv_report, write_json_report, write_markdown_report
from nexus.ollama_client import OllamaClient, OllamaConfig


def run_evaluation(
    *,
    workload_ids: list[str] | None = None,
    size: str = "small",
    seed: int | None = None,
    warmup_runs: int = 1,
    repetitions: int = 5,
    timeout_s: float = 30.0,
    sample_interval_s: float = DEFAULT_SAMPLE_INTERVAL_S,
    out_dir: Path = Path("benchmarks/results/ollama_phase6"),
    use_ollama: bool = True,
    client: OllamaClient | None = None,
) -> tuple[list[WorkloadEvaluationRow], EvaluationSummary]:
    """Execute the end-to-end Phase 6B-6F evaluation pipeline and write reports."""
    specs = [get_workload(wid) for wid in workload_ids] if workload_ids else list(WORKLOADS)
    used_client = client if client is not None else OllamaClient(OllamaConfig.from_env())
    if not use_ollama:
        used_client = OllamaClient(OllamaConfig(enabled=False))

    rows: list[WorkloadEvaluationRow] = []
    for spec in specs:
        used_seed = spec.default_seed if seed is None else seed
        gen = generate_candidate_for_workload(
            spec, size=size, seed=used_seed, client=used_client
        )
        orig_meas = measure_workload(
            spec.workload_id,
            spec.source,
            role="original",
            size=size,
            seed=used_seed,
            warmup_runs=warmup_runs,
            repetitions=repetitions,
            timeout_s=timeout_s,
            sample_interval_s=sample_interval_s,
            enforce_safety=False,
        )
        semantic: SemanticValidationResult | None = None
        cand_meas: AggregatedMeasurement | None = None
        if gen.generation_ok and gen.optimization.suggestion is not None:
            cand_code = gen.optimization.suggestion.alternative_code
            semantic = validate_semantic_equivalence(
                spec.workload_id,
                spec.source,
                cand_code,
                size=size,
                seed=used_seed,
                timeout_s=timeout_s,
            )
            cand_meas = measure_workload(
                spec.workload_id,
                cand_code,
                role="candidate",
                size=size,
                seed=used_seed,
                warmup_runs=warmup_runs,
                repetitions=repetitions,
                timeout_s=timeout_s,
                sample_interval_s=sample_interval_s,
                enforce_safety=True,
            )
        rows.append(
            evaluate_workload_pair(
                category=spec.category,
                gen=gen,
                semantic=semantic,
                orig_meas=orig_meas,
                cand_meas=cand_meas,
                original_source=spec.source,
            )
        )

    summary = summarize_evaluation(rows)
    config: dict[str, Any] = {
        "size": size,
        "seed_override": seed,
        "warmup_runs": warmup_runs,
        "repetitions": repetitions,
        "timeout_s": timeout_s,
        "use_ollama": use_ollama,
        "model": used_client.config.model if use_ollama else "",
        "workloads": [s.workload_id for s in specs],
    }
    env = collect_environment_metadata()
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv_report(rows, out_dir / "results.csv")
    write_json_report(rows, summary, config=config, path=out_dir / "results.json", environment=env)
    write_markdown_report(rows, summary, config=config, path=out_dir / "report.md", environment=env)
    return rows, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run NEXUS Phase 6 Ollama optimization evaluation")
    parser.add_argument("--workloads", default="", help="Comma-separated workload IDs (default: all)")
    parser.add_argument("--size", choices=SIZE_TIERS, default="small")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--sample-interval", type=float, default=DEFAULT_SAMPLE_INTERVAL_S)
    parser.add_argument("--out", default="benchmarks/results/ollama_phase6")
    parser.add_argument("--no-ollama", action="store_true", help="Run baseline measurements without calling Ollama")
    args = parser.parse_args(argv)

    wids = [w.strip() for w in args.workloads.split(",") if w.strip()] or None
    rows, summary = run_evaluation(
        workload_ids=wids,
        size=args.size,
        seed=args.seed,
        warmup_runs=args.warmup,
        repetitions=args.reps,
        timeout_s=args.timeout,
        sample_interval_s=args.sample_interval,
        out_dir=Path(args.out),
        use_ollama=not args.no_ollama,
    )
    print(
        f"[nexus-eval] completed {len(rows)} workload(s); "
        f"equivalent={summary.semantically_equivalent_count}, "
        f"improved={summary.improved_count}, "
        f"reports written to {args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
