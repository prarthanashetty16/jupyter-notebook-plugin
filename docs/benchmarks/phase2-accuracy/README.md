# Phase 2 development evaluation (IN-SAMPLE)

Source: `benchmarks/results/dev-v5-repredict-p2` (prediction-only rerun of the dev-v5 measurements; prediction commit(s) 634ce46). Dev split only; no held-out data was read. The RAM range policy and the time calibration were selected/fit on dev data, so every number below is in-sample development evidence, not a generalisation claim. One Windows laptop, mostly synthetic inputs, single-operation cells.

**Time is evaluated on the calibration's own training data.** The time calibration artifact was fit on `benchmarks/results/phase6-dev-mains`; 360 of 360 points here share its point ids and 323 have byte-identical timing arrays (the same measurements). Some predictions reproduce a measured median exactly. Time accuracy below is therefore a training-fit figure and says nothing about unseen cells.

The benchmark predicts WITHOUT the live hook's 250 ms budget, so the overhead table and the 0% hard-deadline rate do not describe the live hook's fallback behaviour.

## Sample counts

| tier | actual_points | ok_actuals | pred_ok | with_estimate | ram_valid | ram_censored | ram_excluded | time_valid | time_censored | time_excluded |
|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 360 | 322 | 323 | 323 | 283 | 39 | 0 | 211 | 92 | 19 |
| 1 | 360 | 322 | 323 | 323 | 283 | 39 | 0 | 211 | 92 | 19 |

RAM/time error metrics use `valid` actuals only (RAM >= 32 MiB, time >= 100 ms, repeat spread <= 30%), so MAPE never divides by a value the instrument does not trust.

## RAM (MiB; error = predicted expected - measured peak)

| tier | n | mae | rmse | mbe | mape_pct | median_ape_pct | median_signed_pct | coverage_pct | mean_rel_width | above_high_pct | below_low_pct |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 283 | 77.1 | 185.0 | 41.7 | 31.5 | 11.5 | 0.3 | 97.2 | 1.5 | 0.0 | 2.8 |
| 1 | 283 | 21.1 | 55.9 | 16.0 | 6.5 | 2.4 | 0.7 | 98.6 | 1.8 | 0.0 | 1.4 |

Coverage = share of measured peaks inside the displayed [low, high] range.

## Execution time (seconds)

| tier | n | mae | rmse | mbe | mape_pct | median_ape_pct | median_signed_pct | coverage_pct | mean_rel_width | above_high_pct | below_low_pct | bucket_n | bucket_exact_pct | bucket_within1_pct |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 211 | 1.005 | 3.785 | 0.423 | 88.785 | 30.670 | 0.000 | 97.156 | 4.593 | 0.948 | 1.896 | 303 | 72.937 | 99.670 |
| 1 | 211 | 0.818 | 3.719 | 0.506 | 42.406 | 21.921 | 0.000 | 96.682 | 2.931 | 0.948 | 2.370 | 303 | 85.809 | 100.000 |

Interval = [time_low, time_high]; the calibration targets 90% (alpha 0.1). Bucket accuracy = predicted vs measured order-of-magnitude bucket (the only time NEXUS shows), on valid plus below-floor measured times.

## Per operation (Tier 1, the default)

| op | ram_n | ram_median_ape_pct | ram_mape_pct | ram_mbe_mib | ram_coverage_pct | time_n | time_median_ape_pct | time_coverage_pct | bucket_n | bucket_exact_pct |
|---|---|---|---|---|---|---|---|---|---|---|
| astype | 49 | 0.5 | 0.8 | -0.1 | 100.0 | 37 | 26.2 | 100.0 | 62 | 87.1 |
| drop_duplicates | 40 | 12.7 | 15.6 | 26.6 | 95.0 | 38 | 21.1 | 94.7 | 45 | 91.1 |
| groupby | 41 | 1.5 | 6.1 | 11.6 | 97.6 | 31 | 23.9 | 96.8 | 49 | 87.8 |
| merge | 37 | 7.8 | 9.5 | 8.6 | 97.3 | 24 | 23.6 | 100.0 | 30 | 83.3 |
| numpy.sort | 12 | 0.3 | 0.2 | -0.1 | 100.0 | 3 | 0.9 | 100.0 | 16 | 68.8 |
| operator.matmul | 24 | 3.3 | 3.4 | -4.2 | 100.0 | 19 | 8.9 | 100.0 | 28 | 96.4 |
| pandas.concat | 27 | 5.6 | 5.1 | 18.6 | 100.0 | 16 | 28.7 | 93.8 | 26 | 84.6 |
| pandas.read_csv | 24 | 12.6 | 13.4 | 92.5 | 100.0 | 17 | 11.6 | 100.0 | 21 | 90.5 |
| sort_values | 29 | 0.8 | 0.6 | 2.1 | 100.0 | 26 | 41.9 | 88.5 | 26 | 69.2 |

## Analysis overhead (prediction run, ms)

| tier | n | overhead_cold_median_ms | overhead_cold_p90_ms | overhead_cold_max_ms | overhead_warm_median_ms | overhead_warm_p90_ms | overhead_warm_max_ms | hard_deadline_fired_pct |
|---|---|---|---|---|---|---|---|---|
| 0 | 323 | 123.0 | 135.5 | 181.7 | 4.2 | 7.8 | 21.2 | 0.0 |
| 1 | 323 | 154.4 | 291.8 | 798.3 | 30.3 | 172.0 | 681.4 | 0.0 |

## Risk classification (Tier 1; SIMULATED memory limits)

A point is positive at limit L when its measured footprint (inputs + operation peak) exceeds L (`benchmarks.risk_eval`). These are simulated limits, not observed out-of-memory events. Alert = WARN or HIGH_RISK. Rows are (point, limit) pairs: the same 323 points appear once per limit ([64, 128, 256, 512, 1024, 2048, 4096] MiB), so they are not independent.

### Pooled confusion matrix (all limits)

|  | alert (WARN/HIGH) | no alert |
|---|---|---|
| actual exceeds limit | 1119 | 0 |
| actual fits | 143 | 998 |

Precision 0.887, recall 1.000, F1 0.940, false-alarm rate 0.125, UNKNOWN (no answer) 0 of 2260 (0.0%), counted as 'no alert' above.

### Per limit

| limit_mb | n | positives | tp | fp | fn | tn | precision | recall | f1 | false_alarm | unknown | unknown_rate_pct |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 64 | 323 | 314 | 314 | 5 | 0 | 4 | 0.984 | 1.000 | 0.992 | 0.556 | 0 | 0.000 |
| 128 | 323 | 297 | 297 | 12 | 0 | 14 | 0.961 | 1.000 | 0.980 | 0.462 | 0 | 0.000 |
| 256 | 323 | 228 | 228 | 51 | 0 | 44 | 0.817 | 1.000 | 0.899 | 0.537 | 0 | 0.000 |
| 512 | 323 | 172 | 172 | 17 | 0 | 134 | 0.910 | 1.000 | 0.953 | 0.113 | 0 | 0.000 |
| 1024 | 323 | 78 | 78 | 22 | 0 | 223 | 0.780 | 1.000 | 0.876 | 0.090 | 0 | 0.000 |
| 2048 | 323 | 30 | 30 | 33 | 0 | 260 | 0.476 | 1.000 | 0.645 | 0.113 | 0 | 0.000 |
| 4096 | 322 | 0 | 0 | 3 | 0 | 319 | 0.000 | n/a | n/a | 0.009 | 0 | 0.000 |

### Verdict class vs simulated outcome (no four-class ground truth exists)

| risk | fits | exceeds_limit |
|---|---|---|
| HIGH_RISK | 15 | 1106 |
| OK | 998 | 0 |
| WARN | 128 | 13 |

## AI candidate validation (stored Phase 7 candidates, re-scored statically)

24 candidates (Qwen 2.5 Coder 7B and Llama 3.2 3B, medium workloads) with an execution-based semantic verdict from `benchmarks.ollama_eval.correctness` (isolated subprocess, output comparison). *Invalid* = not SEMANTICALLY_EQUIVALENT. Eligible = would be approvable. `before_fix` = the live path before Phase 2 (no required outputs passed; UNKNOWN_COVERAGE approvable); `phase2` = required outputs from `classify_outputs`; `current` = also blocks UNKNOWN_COVERAGE (Phase 3). Candidates were generated with the Phase 7 prompt. Very small sample: rates are descriptive only.

| configuration | candidates | invalid | invalid_rejected | invalid_rejection_rate_pct | false_acceptance_rate_pct | false_rejection_rate_pct | eligible |
|---|---|---|---|---|---|---|---|
| before_fix | 24 | 4 | 1 | 25.0 | 75.0 | 0.0 | 23 |
| phase2 | 24 | 4 | 3 | 75.0 | 25.0 | 0.0 | 21 |
| current | 24 | 4 | 4 | 100.0 | 0.0 | 40.0 | 12 |

Required-output preservation: 21 of 24 candidates assign the workload's declared output; 21 of 24 keep every output `classify_outputs` marks as required.

### Per candidate

| model | workload | semantic | valid | declared_output | declared_output_assigned | required_outputs_assigned | required_outputs | before_fix_status | before_fix_eligible | phase2_status | phase2_eligible | current_status | current_eligible |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen2.5-coder:7b | ol_drop_duplicates | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| qwen2.5-coder:7b | ol_merge | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| qwen2.5-coder:7b | ol_groupby | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| qwen2.5-coder:7b | ol_sort_values | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| qwen2.5-coder:7b | ol_read_csv | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| qwen2.5-coder:7b | ol_astype | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | NO_ESTIMATED_IMPROVEMENT | True | NO_ESTIMATED_IMPROVEMENT | True | NO_ESTIMATED_IMPROVEMENT | True |
| qwen2.5-coder:7b | ol_concat | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| qwen2.5-coder:7b | ol_matmul | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| qwen2.5-coder:7b | ol_numpy_sort | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| qwen2.5-coder:7b | ol_copy | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| qwen2.5-coder:7b | ol_fillna_dropna | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| qwen2.5-coder:7b | ol_value_counts | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| llama3.2:3b | ol_drop_duplicates | SEMANTIC_MISMATCH | False | result | False | False | result | STATIC_CHECKS_PASSED | True | MISSING_REQUIRED_OUTPUT | False | MISSING_REQUIRED_OUTPUT | False |
| llama3.2:3b | ol_merge | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| llama3.2:3b | ol_groupby | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| llama3.2:3b | ol_sort_values | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| llama3.2:3b | ol_read_csv | EXECUTION_ERROR | False | result | False | False | result | REJECTED | False | REJECTED | False | REJECTED | False |
| llama3.2:3b | ol_astype | SEMANTIC_MISMATCH | False | result | False | False | result | UNKNOWN_COVERAGE | True | MISSING_REQUIRED_OUTPUT | False | MISSING_REQUIRED_OUTPUT | False |
| llama3.2:3b | ol_concat | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True | STATIC_CHECKS_PASSED | True |
| llama3.2:3b | ol_matmul | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| llama3.2:3b | ol_numpy_sort | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| llama3.2:3b | ol_copy | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | NO_ESTIMATED_IMPROVEMENT | True | NO_ESTIMATED_IMPROVEMENT | True | NO_ESTIMATED_IMPROVEMENT | True |
| llama3.2:3b | ol_fillna_dropna | SEMANTIC_MISMATCH | False | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |
| llama3.2:3b | ol_value_counts | SEMANTICALLY_EQUIVALENT | True | result | True | True | result | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | True | UNKNOWN_COVERAGE | False |

Static validation never proves semantic equivalence; only the execution-based check above does, and only for these inputs.
