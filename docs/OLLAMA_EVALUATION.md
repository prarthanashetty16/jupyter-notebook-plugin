# NEXUS Phase 6 Ollama Evaluation Guide

## Running a Reliable Evaluation (Windows PowerShell)

Use the `medium` size tier with `5` repetitions and `1` warm-up run so workload durations exceed the 2 ms `psutil` RSS polling interval and medians are less sensitive to OS scheduling jitter:

```powershell
$env:NEXUS_OLLAMA_ENABLED = "true"
$env:NEXUS_OLLAMA_MODEL = "qwen2.5-coder:7b"   # or another installed coding model
python -m nexus.ai_diagnostics
python -m benchmarks.ollama_eval.run --size medium --warmup 1 --reps 5 --out benchmarks/results/ollama_phase6_medium
```

## Why the Initial `small` (`reps=1`) Run Produced Unreliable Timing

- At `--size small`, workloads executed in `0.3–2.3 ms`, which is shorter than the initial `10 ms` RSS polling interval and dominated by `exec(compile(...))` dispatch and OS scheduling noise.
- With `--reps 1`, variance could not be observed (`std = 0`), making small relative differences (such as a `0.22 ms` delta on `ol_numpy_sort`) statistically meaningless.
- On Windows, `peak_wset` is monotonic from process startup (~81 MB Python/pandas/NumPy baseline) and cannot be reset after input setup, so sub-megabyte allocations are censored by setup peak. `median_baseline_rss_bytes` is recorded separately from `median_incremental_rss_bytes`.

## Separating `UNKNOWN` Coverage from Prediction Error

- Workloads where NEXUS has complete operation coverage (`orig_coverage_complete=True`) are scored separately (`complete_ram_accuracy`, `complete_time_accuracy`) from partial/`UNKNOWN`-coverage workloads (`partial_ram_accuracy`, `partial_time_accuracy`).
- Partial predictions are never discarded silently; both counts and missing-measurement counts are reported explicitly.

## Retaining Candidate Source

- `results.json` (`phase6-eval-v1`) persists `original_source`, `candidate_code`, and `candidate_title` for every workload. When Ollama generation fails, `candidate_code` is `null` rather than fabricated.

## Windows Subprocess Isolation Limitations

- Semantic correctness and measurement execute in `python -I` child processes with stripped environment variables, temporary `cwd`, AST safety pre-checks (`check_ast_safety`), non-admin enforcement, and hard timeouts.
- Windows lacks POSIX `fork`, `resource.RLIMIT_*`, and Linux namespaces/seccomp; this is a process-isolation guard, **not** a complete OS security sandbox.
