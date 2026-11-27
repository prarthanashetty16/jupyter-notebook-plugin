# NEXUS Phase 7: Optimization Reliability, Prompt Hardening & Model Evaluation

## 1. Changes Implemented

- **Prompt Hardening** (`src/nexus/ai_optimize.py`): Added mandatory input-variable preservation rules, schema/behavior preservation rules, `Existing kernel input variables` context injection, and `_strip_markdown_fences()` in `parse_optimization_response()`.
- **Input-Preservation Validation** (`src/nexus/ai_validate.py`, `src/nexus/ai_render.py`, `benchmarks/ollama_eval/dataset.py`): Added `check_input_preservation()` and `ValidationStatus` values (`INPUT_DATA_REPLACEMENT`, `INPUT_REASSIGNMENT`, `MISSING_REQUIRED_OUTPUT`) to reject toy-data substitutions, unexpected deletions, and missing required outputs before performance measurement.
- **Per-Repetition Persistence & Conservative Improvement Rules** (`benchmarks/ollama_eval/evaluate.py`, `benchmarks/ollama_eval/report.py`): Persisted `orig_measurement` and `cand_measurement` (`runs`, `mean`, `min`, `max`, `std`, `warmup_runs`, `repetitions`, `sampling_interval_s`) in `results.json` and Markdown tables. Updated `_classify_outcome()` with `HEURISTIC_IMPROVEMENT_NOTE` so unchanged code is classified as `CORRECT_NO_IMPROVEMENT`, positive improvements must exceed run-to-run variation (`max(orig_std_time_s, cand_std_time_s)` for time; 64 KiB for process RSS >= 1 MiB), and >= 10% regressions are never masked by high variance.
- **Controlled Model Override** (`benchmarks/ollama_eval/run.py`): Added `--model` CLI flag and upfront model-availability check that reports `ollama pull <model>` when missing instead of silently substituting another model.

## 2. Files Modified and Created

- **Modified (12 files)**:
  - `src/nexus/ai_optimize.py`
  - `src/nexus/ai_validate.py`
  - `src/nexus/ai_render.py`
  - `benchmarks/ollama_eval/dataset.py`
  - `benchmarks/ollama_eval/evaluate.py`
  - `benchmarks/ollama_eval/report.py`
  - `benchmarks/ollama_eval/run.py`
  - `tests/test_ai_optimize.py`
  - `tests/test_ai_validate.py`
  - `tests/test_ollama_eval_correctness.py`
  - `tests/test_ollama_eval_evaluate.py`
  - `tests/test_ollama_eval_report.py`
- **Created (1 file)**:
  - `docs/PHASE7_EVALUATION.md`

## 3. Verification Status

- **Full repository test suite**: 997 passed, 1 skipped, 998 collected.
  - Note: `tests/test_ollama_live.py` was skipped separately (requires `NEXUS_OLLAMA_ENABLED=true` and an active local Ollama connection).
- **`ruff check .`**: All checks passed!
- **`git diff --check`**: Passed (0 errors).

## 4. Phase 7 Model Comparison (Hardened Prompt, Medium Tier, 5 Repetitions)

> **Note**: The earlier Phase 6 Llama 3.2 3B baseline (`benchmarks/results/ollama_phase6_medium/`, 4/12 semantically equivalent, 5 execution errors, 3 semantic mismatches) used the pre-hardening prompt and is **not** directly comparable to the Phase 7 runs below. Both Phase 7 runs used the same hardened prompt, identical 12 medium workloads, and 5 repetitions (with 1 warm-up).

| Metric | Llama 3.2 3B (Phase 7) | Qwen 2.5 Coder 7B (Phase 7) |
|---|---:|---:|
| Generation success | 12/12 | 12/12 |
| Static validation passes | 4/12 | 6/12 |
| Input-preservation passes | 9/12 | 12/12 |
| Semantic equivalence passes | 8/12 | 12/12 |
| Execution errors / failed cases | 1/12 | 0/12 |
| Semantic mismatches | 3/12 | 0/12 |
| Median RAM reduction (valid) | 2.5% | 1.7% |
| Median time reduction (valid) | 26.5% | 34.5% |
| Complete-coverage RAM MAPE (interval coverage) | 14.1% (42.9%) | 12.3% (57.1%) |
| Complete-coverage Time MAPE (interval coverage) | 44.7% (100.0%) | 49.5% (100.0%) |

## 5. Corrected Qwen Outcome Audit

The original saved Qwen report in `benchmarks/results/ollama_phase7_qwen_medium/` remains unchanged as historical evidence, and its original 12/12 `CORRECT_AND_IMPROVED` classification was incorrect due to two evaluator bugs that have since been fixed in `benchmarks/ollama_eval/evaluate.py`:

- **Unchanged candidate rule**: `ol_astype` returned code byte-for-byte identical to the original (`NO_ESTIMATED_IMPROVEMENT`), so its apparent 10.5% time difference was measurement noise. `_classify_outcome()` now checks `cand_code.strip() == orig_src.strip()` and classifies unchanged code as `CORRECT_NO_IMPROVEMENT`.
- **Noise floor & regression rule**: `ol_matmul` (`a @ b`) reduced median peak RSS by 4.5% but was 4x slower in median time (-302.0%, `cand std = 27.1 ms`). Previously, `time_worse` required `abs(time_delta) > max(orig_std, cand_std)`, which masked the 4x slowdown under high variance. `_classify_outcome()` now flags any >= 10% slowdown or memory increase as a regression/trade-off regardless of variance (`ol_matmul` -> `CORRECT_TRADEOFF`).

Under the corrected classification rules, the 12 Qwen 2.5 Coder 7B candidates break down as:
- **6** improved in both RAM and execution time (`ol_merge`, `ol_sort_values`, `ol_concat`, `ol_numpy_sort`, `ol_fillna_dropna`, `ol_read_csv`)
- **3** faster with negligible RAM improvement (`ol_groupby`, `ol_copy`, `ol_value_counts`)
- **1** RAM improvement with noisy timing (`ol_drop_duplicates`)
- **1** `matmul` trade-off / regression risk (`ol_matmul`: lower RAM, 4x slower median time with high variance)
- **1** unchanged `astype` candidate (`ol_astype`: no actual optimization)

## 6. Limitations

- **Static AST validation**: `check_ast_safety()` and `check_input_preservation()` are conservative static guards (not full dataflow/alias analysis) and do not prove semantic equivalence or performance improvement.
- **Windows subprocess isolation**: `python -I` with stripped environment variables, temporary `cwd`, and timeouts is a process-isolation guard, not a complete OS security sandbox (Windows lacks POSIX `fork`, `RLIMIT_*`, and namespaces/seccomp).
- **Sampled peak RSS**: Interval-based `psutil` RSS sampling (2 ms) can miss short-lived allocation spikes between polls, and Windows `peak_wset` includes process setup overhead (~80 MB Python/pandas baseline).

## 7. Next Steps

1. Perform final review of the Phase 7 diff (`git diff`).
2. Commit Phase 7 changes on `feature/ollama-phase6`.
3. Create a separate UI branch from the committed state for notebook UI integration.
