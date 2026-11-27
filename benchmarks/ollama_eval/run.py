"""Phase 6F: Single CLI entry point for the complete Ollama evaluation pipeline.

Example (Windows PowerShell):
  $env:NEXUS_OLLAMA_ENABLED="true"
  $env:NEXUS_OLLAMA_MODEL="qwen2.5-coder:7b"
  python -m benchmarks.ollama_eval.run --size small --reps 3 --out benchmarks/results/ollama_phase6
"""

from __future__ import annotations

import argparse
from dataclasses import replace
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
from nexus.ai_validate import ValidationStatus
from nexus.ollama_client import OllamaClient, OllamaConfig


def _resolve_client(
    *, use_ollama: bool, model: str | None, client: OllamaClient | None
) -> OllamaClient:
    if client is not None:
        return (
            OllamaClient(replace(client.config, model=model))
            if model is not None
            else client
        )
    if not use_ollama:
        return OllamaClient(OllamaConfig(enabled=False))
    cfg = OllamaConfig.from_env()
    if model is not None:
        cfg = replace(cfg, model=model)
    used = OllamaClient(cfg)
    if not used.config.enabled:
        raise RuntimeError(
            "Ollama is disabled (set NEXUS_OLLAMA_ENABLED=true or pass --no-ollama)"
        )
    avail = used.check_model()
    if not avail.available:
        target = used.config.model or "<unset>"
        raise RuntimeError(
            f"Ollama model {target!r} is unavailable ({avail.reason}). "
            + (f"Install it with: ollama pull {target}" if used.config.model else "")
        )
    return used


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
    model: str | None = None,
    client: OllamaClient | None = None,
) -> tuple[list[WorkloadEvaluationRow], EvaluationSummary]:
    """Execute the end-to-end Phase 6B-6F evaluation pipeline and write reports."""
    specs = [get_workload(wid) for wid in workload_ids] if workload_ids else list(WORKLOADS)
    used_client = _resolve_client(use_ollama=use_ollama, model=model, client=client)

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
            rejected_static = gen.validation is not None and gen.validation.status in (
                ValidationStatus.REJECTED,
                ValidationStatus.INPUT_REASSIGNMENT,
                ValidationStatus.INPUT_DATA_REPLACEMENT,
                ValidationStatus.MISSING_REQUIRED_OUTPUT,
            )
            semantic = validate_semantic_equivalence(
                spec.workload_id,
                spec.source,
                cand_code,
                size=size,
                seed=used_seed,
                timeout_s=timeout_s,
            )
            if not rejected_static:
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
    parser.add_argument("--model", default=None, help="Explicit Ollama model override (e.g. qwen2.5-coder:7b)")
    parser.add_argument("--no-ollama", action="store_true", help="Run baseline measurements without calling Ollama")
    args = parser.parse_args(argv)

    wids = [w.strip() for w in args.workloads.split(",") if w.strip()] or None
    try:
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
            model=args.model,
        )
    except RuntimeError as exc:
        print(f"[nexus-eval] aborted: {exc}")
        return 1
    print(
        f"[nexus-eval] completed {len(rows)} workload(s); "
        f"equivalent={summary.semantically_equivalent_count}, "
        f"improved={summary.improved_count}, "
        f"reports written to {args.out}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
