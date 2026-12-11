# NEXUS Project Phases

## Phase Checklist

- [x] **Phase 1: Foundation** — Repo setup, CI/CD, dummy test
- [ ] **Phase 2: Tier 0 estimators** — AST analyzer, operation registry, closed-form models
- [x] **Phase 3: Benchmark** ✓ **checkpoint** — Evaluation harness, ground-truth measurement
- [ ] **Phase 4: Tier 1 and 2** — Statistics collection, dry-run sampler, extrapolation
- [ ] **Phase 5: Risk and suggestions** — Risk classification, rule-based suggestion engine
- [ ] **Phase 6: Calibration** — Systematic error analysis, uncertainty bounds
- [ ] **Phase 7: UX and robustness** — IPython extension, error handling, edge cases
- [ ] **Phase 8: Real-world evaluation** ✓ **checkpoint** — Test on real notebooks, refine models
- [ ] **Phase 9: Docs and release** — API docs, examples, PyPI release
- [ ] **Phase 10: JupyterLab UI** *(optional)* — Interactive preview panel
- [ ] **Phase 11: Extensions** *(optional)* — GPU, LLM suggestions, other languages

## Decisions and findings

### Phase 1 decisions
- **Platform abstraction**: Using `multiprocessing.spawn` and `psutil` for cross-platform memory measurement
- **Build system**: `pyproject.toml` with setuptools; `src/nexus` layout for clean packaging
- **Linting**: ruff for speed and ease; targets Python 3.10+
- **CI/CD**: GitHub Actions workflows for Windows, Ubuntu; macOS added when needed
- **Minimal dependencies**: Core depends only on psutil, pandas, numpy, ipython

### Phase 1 implementation decisions and findings
- **Hook safety**: analysis runs in a daemon thread with a hard join timeout (budget 250 ms + 50 ms grace) and also polls a cooperative `Deadline`. A timed-out analysis is abandoned and NEXUS stays silent. Known cost: an abandoned thread can briefly keep running (it stops at the next deadline check).
- **Re-entrancy**: `_in_hook` blocks anything fired while analysing; `_active` counts cells between pre/post so a cell run from inside a cell (`get_ipython().run_cell`) is ignored. `post_run_cell` after `%load_ext nexus` arrives with no matching pre and is ignored.
- **Detection is syntactic**: `x.copy()` is reported even if `x` is a list; models must confirm types from the inspected state. Method ops are named by bare method (`drop_duplicates`), module functions canonically (`pandas.read_csv`). Ops come back in execution order.
- **Magics**: `%time`/`%timeit`/`%%time`/`%%capture` keep their body for analysis; other magics, `!` and `?` lines become `pass`; unknown cell magics (`%%bash`) drop the cell.
- **No dataflow yet**: only `df2 = df` aliasing. A variable created earlier in the same cell (`a = np.zeros(..); a @ a`) has no descriptor because it is not in the namespace yet; Tier 0 models must treat such inputs as unknown, not guess.
- **State cost**: pandas/numpy are found via `sys.modules` (never imported by NEXUS). Text-column deep memory uses a deterministic strided sample (default 10k rows) scaled to full length; `sampled=True` marks it. Strided sampling can be biased on periodic data. Variables not described within budget are listed in `Inspection.skipped`, never partially described.
- **Cgroups**: v1 and v2 limits are read only on Linux; usage is the working set (usage minus inactive file cache). Tested with fake cgroup trees only, **not yet verified in a real container or Colab**.
- **Test caveat**: `pre_run_cell` does not fire for `silent=True` runs, so `ipython script.ipy` does not trigger NEXUS; the process-level test pipes cells through stdin instead.
- Dev environment has pandas 3 (default `str` dtype); the text-column path handles it. Not yet run against pandas 1.5/2.x.
- Fixed Phase 0 slips: empty `benchmarks/` and `examples/` were untracked (added `.gitkeep`); `.gitignore` wrongly excluded `*.json/*.csv/*.ipynb`; package discovery now includes subpackages.

### Open questions for Phase 2
- Which pandas/numpy operations to prioritize for Tier 0 models?
- Sampling strategy for `memory_usage(deep=True)` on large objects?
- How to safely sandbox dry-runs in Tier 2 without breaking user kernels?


## Phase 3: benchmark harness and baseline results (small suite)

> **Superseded/provisional:** every number in this section was measured with the flawed v1 instrument. See "Phase 3b" below.

Phase 2 is **not** ticked: Phase 3 needed something to measure, so a first-draft Tier 0 model set
(`drop_duplicates, merge, groupby, sort_values, read_csv, astype, concat, matmul, np_sort`) was
written from first principles *before any benchmark data existed* and frozen. Their constants are
guesses (`models/_util.py`); nothing was tuned after seeing results.

### What was built
- `nexus.measure.measure_call`: spawned process per repeat; parent polls child RSS every ~2 ms;
  RAM = incremental peak (max RSS minus RSS after setup); time measured inside the child.
- `benchmarks/`: `datasets.py` (seeded generators), `suite.py` (28 cases x sizes), `workers.py`,
  `runner.py` (resumable, sequential, memory-capped, CSV), `evaluate.py` (metrics, report, figures).
- Run: `python -m benchmarks small` (about 3 minutes, 87 points) or `full` (1e4..1e7 rows);
  `make bench-small` / `make bench-full`. Snapshot of this run: `docs/benchmarks/small-baseline/`.

### Run
Windows 11, 16 logical CPUs, pandas 3.1.1, numpy 2.5.5, sizes 1e4 / 1e5 / 5e5 rows (matmul dims
200/500/1000), 3 repeats, 87/87 points completed, memory cap 1.4 GB. Tier 0 only.

### Measured accuracy (Tier 0, all operations pooled)
| | valid points | median rel. error | p90 rel. error | bias (pred/actual) | coverage of [low, high] | mean range width |
|---|---|---|---|---|---|---|
| RAM | 53 | 92% | 558% | 1.9x (over) | 70% | 243% |
| Time | 35 | 69% | 472% | 1.65x (over) | 80% | 378% |

Only 53 of 87 points have a RAM actual >= 1 MiB and only 35 a time >= 10 ms; the rest are below the
validity floor (RSS polling and timer noise) and are excluded. Analysis overhead: median 2.6 ms,
p90 5.0 ms, max 6.3 ms (budget 250 ms), at these sizes. Estimates were produced for every point.

| op | RAM median err | RAM bias | RAM coverage | time median err | time coverage |
|---|---|---|---|---|---|
| astype | 32% | 0.69 | 71% | 87% | 100% |
| drop_duplicates | 59% | 1.59 | 100% | 28% | 100% |
| groupby | 308% | 4.08 | 100% | 57% | 67% |
| merge | 533% | 6.33 | 45% | 59% | 86% |
| numpy.sort | 2% (n=1) | 1.02 | n=1 | n/a | n/a |
| operator.matmul | 261% | 3.61 | 100% | 501% | 0% |
| pandas.concat | 50% | 1.32 | 50% | 35% | 100% |
| pandas.read_csv | 60% | 0.63 | 100% | 140% | 67% |
| sort_values | 140% | 2.40 | **0%** | 95% | 60% |

### Findings
**Predictable at Tier 0 (RAM, within roughly 2x):** `astype` numeric-to-numeric (bias 0.96-0.98),
`drop_duplicates` on numeric data (0.98), `concat` of numeric frames (0.82), `read_csv` on numeric
files (0.98). `drop_duplicates` peak RAM was driven by data size and dtype, not duplicate fraction:
at 500k rows `mixed_dup0` peaked at 61 MB and `mixed_dup50` at 71 MB while output size halved
(90 MB to 49 MB). That supports the stated cost-driver claim for peak RAM; it was seen on one dataset
family and one machine only.

**Not predictable at Tier 0:**
- `merge`: over-predicted 6x (bias 6.3, 55% of actuals below the predicted low). The model assumes
  output rows = max(n_left, n_right); the real output here was at most the right side (n/2), and
  string columns were far cheaper than assumed. Overlap and fan-out variants differ by 2x in
  output but Tier 0 cannot see them.
- `groupby`: over-predicted 4x; the analyzer reports only the `groupby` call, not the aggregation
  after it, so aggregated columns and group count are unknown.
- `sort_values`: consistently over-predicted 2.4x with 0% coverage; the hypothesis "result is a full
  copy, peak ~ input bytes" is **falsified** here: peak was well below the frame's deep size.
- Anything with text columns: `drop_duplicates/strings` 2.65x, `concat/mixed` 1.9x. Likely cause:
  `memory_usage(deep=True)` counts every shared Python string once per reference, but generated and
  `read_csv`-style low-cardinality strings share objects, so deep bytes overstate resident memory.
  This is an input-descriptor problem (state inspector), not only a model problem. Hypothesis, not
  yet isolated.
- Time constants are poor where they depend on the machine or the codec: `read_csv` numeric 12.9x
  over (parse rate guess far too low), `matmul` 6x over, `sort_values` by string 5.7x over.

**Ranges:** RAM ranges are too wide for `merge`, `groupby`, `matmul`, `read_csv` (width 300-620%)
while `sort_values` (68%), `concat` (70%) and `astype` category cases are too narrow and miss
(coverage 0-50%). The 70% pooled RAM coverage is flattered by systematic over-prediction plus wide
ranges; the misses are almost all *below_low* (actual smaller than predicted low). Under-prediction
beyond the range (`above_high`) was only 2% of RAM points. Time bands (fixed 0.25x..4x) are 375%
wide everywhere and cover 80%.

**OOM warnings:** with this suite the largest footprints are under 256 MB, so only the 64 MB (25
positives) and 128 MB (11 positives) limits have positives. At 64 MB the `expected` rule scored 100%
precision/100% recall and the `high` rule 69%/100%; at 128 MB `high` was 50%/91% and `expected`
53%/73%. At 256 MB and above there are no positives, only false alarms from `high` (8 at 256 MB, 5 at
512 MB). **OOM precision/recall at realistic limits is not measurable until the full suite runs.**

### Measurement validity problems (must be resolved before trusting ground truth)
1. **RSS under-measures when the allocator reuses freed memory.** `np.sort` of a random 100k array
   (800 KB) peaked at 0 B, and a *sorted* 500k array (4 MB) at 0.1 MB while the *random* 500k array
   showed 3.9 MB for the identical allocation. `drop_duplicates(subset=["s0"])` peaks (0.26-0.5 MB)
   are implausibly small too. Setup garbage freed before the baseline can be reused by the operation.
2. 34 of 87 points have RAM actuals under 1 MiB and 52 of 87 time actuals under 10 ms, so the small
   suite validates mostly the 5e5-row points. Sizes of 1e6+ are needed for reliable numbers.
3. `input_bytes` is deep memory (see string-sharing issue above); it is not resident bytes.

### Recommendations for Tiers 1 and 2
1. First fix the ground truth: add a cross-check (e.g. build inputs by loading from disk so setup
   leaves no reusable garbage, or `tracemalloc` for numpy allocations) and run the full suite.
2. Tier 1 should compute the quantities that dominated the errors: join key overlap and fan-out,
   distinct-group count, duplicate fraction (from a bounded sample), string cardinality and whether
   strings are shared objects (sample `id()` uniqueness), so descriptors report resident bytes rather
   than deep bytes. Expose the aggregation after `groupby` from the analyzer.
3. Tier 2 (sampled dry run) should target `merge`, `groupby` and `read_csv`, where Tier 0 ranges are
   widest, and all time estimates that depend on throughput (`read_csv`, `matmul`, string sorts).
4. Replace fixed throughput constants with a one-time per-machine micro-benchmark (Phase 6).

### Tuning ideas (logged, NOT applied)
- merge: output rows from a sampled key intersection; lower the string-column row-byte weight.
- sort_values: peak well below input bytes; revisit the "full copy" term once resident bytes are used.
- groupby: model group count from sampled distinct count; stop assuming 30% value copy.
- read_csv: parse rate and expansion factor depend on dtype mix; sniff the header/first rows (Tier 1).
- matmul: BLAS flop rate and buffer constant; measure rate at first use.
- time bands: derive from measured spread instead of a fixed 0.25x..4x.
- model confidence values are unvalidated priors; calibrate against coverage in Phase 6.

### Decisions
- Predicted/actual RAM is *incremental peak* (inputs excluded); chosen because it is what an OOM
  check compares against free RAM.
- Validity floors (1 MiB RAM, 10 ms time) are measurement-reliability filters, reported with counts.
- The harness kills children above a memory cap (default 40% of available RAM, max 8 GiB) and skips
  points whose estimated footprint exceeds it; both outcomes are recorded, never dropped silently.
- Results are CSV (no pyarrow dependency); matplotlib is the `bench` extra.


## Phase 3b: measurement instrument fix and re-baseline (v2)

### Measurement flaw (finding)
The Phase 3 instrument polled the child's RSS every ~2 ms and took the maximum. That **under-measures
whenever the allocator reuses memory freed during setup** and misses short spikes. Evidence from v1:
a 100k `np.sort` (800 KB array) peaked at 0 B; a *sorted* 500k array at 0.1 MB versus 3.9 MB for the
*random* array doing the identical copy; `drop_duplicates(subset=["s0"])` peaks implausibly small.
Every v1 accuracy number was therefore measured against a faulty ground truth and is **provisional /
superseded** (the v1 report is kept as `docs/benchmarks/small-baseline-v1/`). The v1 verdicts quoted in
the Phase 3 section above should be read through the v1-to-v2 table below.

### New instrument (`nexus.measure`, `benchmarks/store.py`)
- RAM = OS-tracked peak counter read *inside the measured process* (Windows `peak_wset`, Linux `VmHWM`,
  macOS `ru_maxrss`) behind one function, `read_memory`. Polling is kept only as a cross-check.
- Inputs are generated once, cached to disk as `.npy` (one per column) and **loaded** in the child
  (`DataFrame(dict, copy=False)` leaves no transient), then `gc`, then baseline = RSS and setup peak =
  OS peak. Operation peak = OS peak after minus baseline.
- The Windows/macOS peak counter cannot be reset (verified: a 100 MB allocation after a freed 200 MB
  is invisible). If the operation never exceeds the setup peak the run is **censored** (upper bound
  recorded, delta `None`), never 0. Linux resets the counter after setup via `/proc/self/clear_refs`
  (**untested here; only Windows was available**).
- Floors (configurable): RAM 32 MiB above baseline, time 100 ms; spread = (max-min)/median over 3
  repeats, excluded above 30%. Every report shows valid / censored (below setup peak, below floor) /
  excluded counts separately. Every result row records python, pandas, numpy, pyarrow ("none" here),
  pandas default string dtype (`str`; generated text columns are `object`), OS, CPU, RAM, git commit.
- Suite sizes raised to 300k / 1M / 3M rows (matmul 1000-3000); `full` is 100k-10M but was **not run**.

### Instrument validation (`tests/test_measure_validation.py`, 13 tests, passing on Windows)
Known allocations measure within +/-10%: `np.ones` 100 MiB, `bytes` 100 MiB, repeated allocate/free
(peak not sum), `np.sort` of random and sorted 100 MiB arrays (the v1 regression: now both within 10%
of 100 MiB and of each other), DataFrame copy. A `df.copy()` of a frame stored as 4 float blocks
measured 2x the data (200 MiB) against my first expectation of 1x; `tracemalloc` (independent oracle)
confirms pandas consolidates blocks on copy, so the instrument was right and the expectation wrong. The
test now uses `tracemalloc` as the oracle for both single-block (1x) and multi-block (2x) frames. Frame
block layout therefore changes copy-like peaks by 2x, which Tier 1 may need to model. Setup garbage:
measured on Linux, censored with an upper bound on Windows (tested, never 0). Cross-check on the v2 run:
polled RSS never exceeded the OS peak (0 of 246 runs), median poll/OS ratio 0.98.

### v2 run
Windows 11, pandas 3.1.1, numpy 2.5.5, no pyarrow, 16 logical CPUs, 3 repeats, 1.5 GB memory cap;
7.7 minutes. 82 points measured, 5 skipped (merge at 3M rows, estimated above the cap). Spread
exclusions: 0 (repeats were highly consistent). Setup-peak censoring: 0 (disk loading works). Machine
profile calibrated with `nexus-calibrate-machine` (e.g. CSV parse 483 MB/s vs the old guess of 80 MB/s).

| | | valid | censored | excluded | median err | p90 err | bias | coverage | width |
|---|---|---|---|---|---|---|---|---|
| RAM | v1 | 53 | n/a | 34 (below old floor) | 92% | 558% | 1.92 | 70% | 243% |
| RAM | v2 | 46 | 36 | 0 | 64% | 268% | 1.35 | 78% | 197% |
| Time | v1 | 35 | n/a | 52 (below old floor) | 69% | 472% | 1.65 | 80% | 378% |
| Time | v2 | 37 | 45 | 0 | 64% | 85% | 0.38 | 81% | 378% |

v1 and v2 differ in sizes (v2 is 3-6x larger) as well as instrument, so per-point comparison is not
possible; pooled and per-operation comparisons are in `docs/benchmarks/small-baseline-v2/comparison.md`.
RAM models and priors were **not changed**, so RAM movement is instrument plus sizes. Time models read the
calibrated profile, so time movement mixes instrument and calibration. Re-scoring the *same v2
measurements* with the old default constants separates them:

| time model (same v2 actuals) | valid | median err | p90 err | bias | coverage |
|---|---|---|---|---|---|
| default (guessed) constants | 37 | 66% | 335% | 1.25 | 81% |
| calibrated constants | 37 | 64% | 85% | 0.38 | 81% |

Calibration cut the worst-case time error (p90 335% to 85%) but introduced a systematic 2.6x
**under**-prediction: microbenchmark throughputs measure warm, in-cache, small workloads, and the time
models omit page-fault, allocation and per-column overheads. Not tuned; logged as a finding.

### Which earlier verdicts changed
Unchanged by the better instrument (so not artifacts): `merge` over-predicted ~5x (bias 5.2), `groupby`
over-predicted ~2x (2.1, down from 4.1), `sort_values` over-predicted ~2.3x with **0% RAM coverage**
(the "peak ~ input bytes" hypothesis stays falsified), text-heavy `drop_duplicates` over-predicted 2.7x,
`concat` of mixed frames 2x. `drop_duplicates` peak RAM is independent of duplicate fraction: at 3M rows
`mixed_dup0` and `mixed_dup50` both peaked at 335 MB (identical to within 0.1%), while output size halves;
this cost-driver claim is now solidly supported on this dataset family.
Changed: `matmul` RAM bias 3.6 to 0.96 (the v1 figure came from tiny 200-1000 matrices where the assumed
BLAS buffer dominated); `read_csv` RAM went from 0.63 to **0.37** (under-prediction, up to 2.8x on string
files: 1327 MB actual vs 466 MB predicted at 3M rows, though inside the wide [low, high]); `astype` to
category on high-cardinality strings is under-predicted 2.3-4x. Under-predicting verdicts matter more than
over-predicting ones for OOM warning. `np.sort` is now measured correctly (1M sorted: 7.7 MB vs 8 MB
expected; 3M: 23.0 MB vs predicted 22.9 MB) but every point is below the 32 MiB floor, so it is censored
and reported as such: it needs >= 5M rows. Time: `matmul` bias 6.0 to 0.81 and `read_csv` 2.4 to 0.37
(calibration effect, see above); other operations moved from over- to under-prediction for the same reason.

### OOM warnings with v2 (pooled across ops/sizes, tier 0)
Positives exist for 64-1024 MB limits (66, 49, 34, 19, 3). Rule `expected`: precision/recall 96/98% (64 MB),
89/96% (128), 86/91% (256), 95/95% (512), 17/33% (1024, 3 positives). Rule `high`: recall 97-100% but
precision 68-75% at 128-512 MB and 16% at 1024 MB. Caveats: pooled over operations and sizes (large
inputs dominate, so this is easier than per-operation use), uses *deep* input bytes on both sides, and has
very few positives above 512 MB. Treat as indicative only.

### Remaining caveats
Windows only (Linux reset path and macOS `ru_maxrss` path untested; CI will exercise Linux). Synthetic data.
`full` suite (up to 10M rows) not run. Resident vs deep input bytes: the harness now records
`input_resident_bytes` for this check, not yet analysed. Analysis overhead unchanged (median 4.2 ms,
max 14.9 ms of the 250 ms budget).

### Additional decisions
- Throughput constants moved to `nexus.machine.MachineProfile` (cached JSON, `nexus-calibrate-machine`;
  uncalibrated defaults equal the old guesses and are used when no profile exists). Other priors (expansion
  factors, group-count prior, bands) are unchanged. Calibration runs only on its own microbenchmarks.
- Runner now also generates missing predictions when an actual already exists (bug found during the
  ablation; regression test added), and has `--no-calibrate` for the default-constants ablation.


## Phase 3c: full baseline preparation, dev/test split, cross-platform check

> **Superseded in part by Phase 3d:** the 18 "test" cases described here are now the *exposed-v1* group (their values were printed to the console and run.log); the sealed split is `test-v2`.

No estimator model or prior was changed in this phase. Only the calibration *primitives* (item 4) changed.

### Dev/test split (frozen, `benchmarks/split.json`)
- **Unit = case** (operation + source + dataset configuration). All sizes of a case stay together, so the
  split is by configuration, not by row or size. 47 cases: **29 dev**, **18 test**.
- **Rule:** dev = every case already present in a committed report under `docs/benchmarks` (all of these
  were examined in Phases 3 and 3b); test = every other case, never measured or evaluated before the freeze.
- The test cases are *new configurations* the dev cases never use: null rates, zipfian ("real_like") value
  distributions, datetime keys, longer strings, `outer`/`right` joins, two-key groupby, three-frame concat,
  rectangular matmul, reverse-sorted and float32 arrays, int32 casts, datetime-to-str. Each of the 9
  operations has at least one dev and one test configuration. Expect test results to be worse than dev:
  that is the point (the models were designed while looking at the dev cases).
- `split.json` stores SHA-256 digests of both lists; `load_split` refuses a modified file. Tests assert the
  test cases appear in no committed report, every suite case is classified exactly once, and a case is never
  split across dev and test.
- **Guard.** Dev tooling (`load_joined`, reports, `compare`, calibration, anything built on them) reads only
  `actuals.csv`/`predictions.csv`. The runner writes test-split results to `<results>/sealed/` and
  `load_joined` refuses dev files containing a test case. The normal report shows only the *count* of test
  points measured. The test split is read only by
  `python -m benchmarks evaluate <dir> --final --reason "..."`, which requires a reason, logs every use in
  the **Test-split access log** section of this file, and writes `final_report.md` with dev and test
  results in separate sections. A test scans the source tree and fails if other modules reference the sealed
  area, and checks `nexus.calibrate` never imports benchmark code. Limitation: this is procedural; the sealed
  CSVs are plain files and anyone can open them.

### Suite extension and the full run
- `full` suite: rows 1M / 3M / 10M / 30M (matmul dims 2000-8000; `np.sort` arrays 5M-100M elements; `read_csv`
  capped at 3M rows). At the default floors most points now exceed 32 MiB. Points above the memory cap are
  recorded as `skipped_cap`, never dropped. 180 points in total (111 dev, 69 test); `--max-size 10000000`
  leaves 136.
- Runner: dev split first, resumable (re-run the same command; finished actuals are kept, missing predictions
  are filled), Ctrl+C safe, `run.log` plus an atomically written `progress.json`; `python -m benchmarks status
  <dir>` (second terminal) prints state, ETA, counts by outcome and the last log lines; `python -m benchmarks plan`
  is a dry run showing how many points fit under a cap.
- This full run was deferred because the reference machine had only 4.0 GiB of 15.6 GiB RAM free. The
  [evaluation guide](EVALUATION.md) describes the current benchmark workflow.

### Memory blocks feature
`FrameDescriptor.n_blocks` and `.consolidated` (`nexus.state.frame_block_info`): reads `df._mgr.blocks`
defensively, never mutates the frame (it does not call `_consolidate`), and returns `(None, None)` if pandas
internals change or the object is unusual. `consolidated` means "no two blocks share a dtype". Shown in
verbose output; recorded as `input_blocks` in benchmark rows; **no model uses it**. Motivation: Phase 3b showed
a 4-block frame's `copy()` peaks at 2x its size.

### Calibration primitives v2 (information only)
Changes: working sets 64-256 MB (far beyond cache), outputs allocated fresh in every repetition (cold
first touch included), CSV file ~100 MB, plus separately measured `warm_copy_bps`, `first_touch_bps` and
`page_fault_s_per_byte` (~0.2 ns/byte here; informational, unused by models). Cached profiles from the
older version are re-measured automatically (`calibration_version`). Calibration took 29 s. It was run
**once**; nothing was fitted to benchmark points, and no iteration followed.
Effect on the *existing* v2 dev measurements (same actuals; predictions only re-run):

| time model | valid | median err | p90 err | bias | coverage |
|---|---|---|---|---|---|
| default guesses | 37 | 66% | 335% | 1.25 | 81% |
| calibration v1 (small, warm primitives) | 37 | 64% | 85% | 0.38 | 81% |
| calibration v2 (large, cold primitives) | 37 | 47% | 116% | 0.93 | 97% |

Per-operation time bias (default / v1 / v2): drop_duplicates 0.64 / 0.35 / 1.00, sort_values 1.66 / 0.45 /
1.41, merge 1.41 / 0.41 / 1.48, astype 1.09 / 0.60 / 0.90, matmul 5.99 / 0.81 / 0.93, concat 0.76 / 0.16 /
0.70, groupby 0.42 / 0.32 / 0.71, read_csv 2.23 / 0.37 / 0.37. RAM numbers are unchanged (RAM models do not use
the profile). Caveats: these are the same dev points used to understand the problem in Phase 3b, so the
improvement is not an independent test (the test split exists for that); coverage rose partly because wider
time bands (x0.25..x4 around a better-centred value) cover more; `read_csv` remains 2.7x under-predicted
(a ~100 MB mixed CSV parse microbenchmark does not capture string/category construction); the p90 got
slightly worse (85% to 116%).

### CI
`.github/workflows/ci.yml`: lint on ubuntu; tests on ubuntu, windows and macOS, each on Python 3.10 and 3.12
(`fail-fast: false`), with the instrument validation suite as its own step on every platform. The old
workflow only triggered on `main`/`develop` while this repo's branch is `master`; it now triggers on every
push and pull request. **CI has not run:** the repo has no remote. Local Windows is the only platform
verified; Linux and macOS behaviour (the `/proc/self/clear_refs` reset path, macOS `ru_maxrss`, macOS memory
compression affecting RSS) is untested.

### What remains unvalidated
- Linux and macOS (instrument validation, reset path, calibration), and Python 3.10 (only 3.12 run here).
- The full suite, including every >3M-row point and the 1-4 GB points; the 5M+ element `np.sort` cases.
- The test split has not been measured or evaluated at all; all accuracy figures so far are dev-split.
- Real (non-synthetic) data; string-sharing vs resident bytes (`input_resident_bytes` is recorded, not analysed).
- The OOM precision/recall figures (pooled, deep input bytes, few positives above 512 MB).

## Test-split access log

Every use of the sealed test split is recorded here by `evaluate --final` (timestamp, git commit, results
directory, number of test points, reason, command). Entries are appended below. The first records an exposure of the version-1 test split (not a final evaluation); there has been no `evaluate --final` access to `test-v2`.
- 2026-11-17 | EXPOSURE (not an `evaluate --final` access) | split version 1, test group (18 cases, 52 points, full suite, `--max-size 10000000`) | what: measured peak RAM and time, censoring/classification detail and Tier 0 predicted RAM and time for those points were printed to the console and written to `benchmarks/results/full/run.log` | how: `run_suite` logged one detailed line per point for every split; only the CSV files had been separated into `sealed/`, the log path was missed | reported by the project owner | consequence: group renamed `exposed-v1` (development and diagnosis only, never final claims), replaced by the new sealed `test-v2` (17 cases); runner now logs id/status/elapsed only for sealed groups | NOT scrubbed yet: the run.log was not present in this workspace; run `python -m benchmarks.maintenance scrub-logs benchmarks/results/full`
- 2026-11-17 20:32:09 | git `99f9f01` | val-v3 | results `benchmarks/results/val-v3` | 105 val-v3 points | reason: 4b held-out check of Tier 1 | `python -m benchmarks evaluate benchmarks/results/val-v3 --val --reason 4b held-out check of Tier 1`  **[aborted, no report produced: `evaluate --val` failed with FileNotFoundError before reading any value; fixed in the following commit]**
- 2026-11-17 21:55:59 | git `297c09f` | val-v3 | results `benchmarks/results/val-v3` | 105 val-v3 points | reason: 4b held-out check of Tier 1 | `python -m benchmarks evaluate benchmarks/results/val-v3 --val --reason 4b held-out check of Tier 1`
- 2026-11-17 | RECLASSIFICATION (not an `evaluate` access) | val-v3 -> dev | the val-v3 report (`benchmarks/results/val-v3/validation_report.md`, one `evaluate --val` access, logged above) was read by the developer and a reviewer, so val-v3 is no longer held out. Split version 4 merges its 36 cases into dev (list kept as `provenance["val-v3"]`) and freezes the new held-out `val-v4` (40 cases, never run). Its results were copied into `benchmarks/results/dev-v4-before/` with `python -m benchmarks.maintenance migrate-val3`. test-v2 stays sealed and unrun.
- 2026-11-17 23:50:48 | git `b5997d1` | val-v4 | results `benchmarks/results/val-v4` | 119 val-v4 points | reason: 4b.2 held-out check of the repaired Tier 1 | `python -m benchmarks evaluate benchmarks/results/val-v4 --val --reason 4b.2 held-out check of the repaired Tier 1`
- 2026-11-18 10:38:26 | git `b5997d1` | val-v4 | results `benchmarks/results/val-v4` | 119 val-v4 points | reason: 4b.2 held-out check of the repaired Tier 1 | `python -m benchmarks evaluate benchmarks/results/val-v4 --val --reason 4b.2 held-out check of the repaired Tier 1`
- 2026-11-18 | RECLASSIFICATION (not an `evaluate` access) | val-v4 -> dev | val-v4 failed its pre-registered criterion (Tier 1 above_high 5.4% per point vs 3%) and its report was read by the developer and a reviewer. Split version 5 merges its 40 cases into dev (list kept as `provenance["val-v4"]`) and has NO held-out validation group. Results copied to `benchmarks/results/dev-v5/` with `maintenance migrate-val4`. test-v2 stays sealed and unrun.
- 2026-11-18 | CREATION (not an access) | val-v5 | split version 6 freezes `val-v5` (47 configurations, seeds >= 501, no generator value shared with dev, the former val-v3 / val-v4 or test-v2; sizes up to 30M rows, np.sort to 400M, matmul to 16000) as the held-out validation group for a Linux machine with >= 32 GB RAM. NOT run and no value read. Created in Phase 4d after the controller rules and success criteria were pre-registered (docs/benchmarks/phase4d-preregistration.md).
- 2026-11-23 12:57 / 13:22 | multicell held-out groups v2 (15 configurations, 30 cells) and v3 (32 configurations, 64 cells) | `multicell.run run/evaluate --version 2|3 --heldout` once each on `models-frozen-v3` (6e18e33), Windows laptop, mains | reasons: Phase 7 held-out check of models-frozen-v3 (group v2 / group v3) | detail log: `docs/benchmarks/phase7-heldout-access-log.md`.
- 2026-11-23 | RECLASSIFICATION (not an access) | multicell groups v2 and v3 -> dev | both reports were read; both groups are CONSUMED and are dev data for v4 (`split_v2.json` / `split_v3.json` are not edited; a v4 held-out check needs a new group). val-v5 and test-v2 stay sealed and unrun.
- 2026-11-22 15:31:26 / 15:33:09 | Phase 6c multi-statement HELD-OUT part (11 configurations, 22 cells) | `multicell.run run --heldout` once on `models-frozen-v2` (head `1ec7167`, reference profile `987c455be3cc`, mains), then `evaluate --heldout` | reason: Phase 6c held-out check of the cell model | detail log: `docs/benchmarks/phase6c-heldout-access-log.md`.
- 2026-11-22 15:39:13 | same results, `evaluate --heldout` again | reason: formatting fix only, no re-measurement (the `actual` and `v1_bias` columns were printed as percentages; no figure changed). Same time: the stored rows were read and the Tier 1 predictions re-run (prediction only, no measurement) for the information-only follow-up `docs/benchmarks/phase6c/heldout_followup.md`.
- 2026-11-22 | RECLASSIFICATION (not an access) | multicell held-out part -> dev | its report was read; the 22 cells are dev data from now on (`split_v1.json` is not edited; a future held-out check of the cell model needs a new group). test-v2 and val-v5 stay sealed and unrun.

## Phase 3d: test-split integrity repair and baseline diagnosis

No estimator model or constant was changed in this phase.

### Exposure of the version-1 test split (what happened and what was done)
- **What was exposed.** During the first full run (Phase 3c commands), the runner printed, to the console and
  to `benchmarks/results/full/run.log`, one detailed line per point for *every* split: measured peak RAM and
  time, the censoring/classification detail, and the Tier 0 predicted RAM and time. That included the 52 points
  of the 18 version-1 test cases. Reported by the project owner after the run.
- **How.** Phase 3c separated only the result *files* (`sealed/`); the console/log path was not covered by the
  guard and nobody checked it. The guard tests covered CSVs, reports and imports, not log output.
- **Consequence.** The version-1 test group is renamed **`exposed-v1`**: it may be used for development and
  diagnosis but **never for final claims**. A fresh sealed group, **`test-v2`**, replaces it (below). The
  exposure is recorded in the access log at the end of this file.
- **Runner fix.** For any sealed group the runner now logs only `[i/N] <point id>: <status> [<elapsed>s]`
  (no predictions, actuals, censoring or classification detail), and on a harness error only the exception
  *type* (no message, no traceback). Regression tests assert the exact line format and that non-sealed groups
  still log values. `status`, `progress.json` and the normal report already showed only ids/counts.
- **Scrub tooling.** `python -m benchmarks.maintenance scrub-logs <dir>` rewrites every log line naming an
  exposed-v1 or test-v2 point down to timestamp, index, id, status and elapsed time (idempotent, tested);
  `migrate-exposed <dir>` moves the exposed-v1 rows from `sealed/` into the development files with
  `split=exposed-v1` (tested).
- **NOT done: the existing `run.log` could not be scrubbed and the full-run results could not be analysed.**
  `benchmarks/results/full/` (and its `run.log`) does not exist in this workspace: the full run's output is not
  on this machine's copy of the repo, and no other copy was found. Both scrubbing and `docs/benchmarks/full-v3/`
  need that directory. Run these where the results are (or copy the directory to `benchmarks/results/full`):
  `python -m benchmarks.maintenance migrate-exposed benchmarks/results/full`, then
  `python -m benchmarks.maintenance scrub-logs benchmarks/results/full` (also scrub any saved terminal output
  or pasted copies yourself; the tool only knows `*.log` files), then
  `python -m benchmarks.diagnose benchmarks/results/full --out docs/benchmarks/full-v3`.

### Split version 2 (`benchmarks/split.json`, frozen 2026-11-17, digests per group, history kept)
| group | cases | status |
|---|---|---|
| `dev` | 29 | examined in Phases 3/3b |
| `exposed-v1` | 18 | the old sealed split; values were printed; development/diagnosis only |
| `test-v2` | 17 | **sealed**, never run or evaluated |

- `test-v2` cases are named `v2/...`, cover all 9 operations (2 configurations each, 1 for matmul), and differ
  from every dev and exposed-v1 configuration: tests assert (a) no input configuration is equal (compared
  independent of row count), (b) no random seed is shared (v2 seeds are 101-123 and 1103/1104), (c) at least 10
  cases use generator options no dev or exposed case uses, and (d) none appears in a committed report.
- New generator options (defaults reproduce every earlier dataset **bit for bit**, regression-tested with
  portable content hashes): `zipf_exponent` (heavier skew, 1.8), `null_pattern="clustered"` (nulls in runs of
  ~64 rows), `str_len_dist="variable"` (lognormal string lengths 3..4x), `ordering="block_sorted"` (sorted within
  4096-row blocks), zipfian right-key fan-out in joins, `nearly_sorted` and `few_unique` (int64) arrays. Join
  shapes: right smaller (0.25x, skewed fan-out, left join) and right larger (1.5x, 30% overlap). Also new:
  composite string keys with variable lengths, five-frame and unequal-frame concat with `ignore_index`, a
  tall-skinny matmul, categorical-heavy and datetime-heavy CSVs, `int -> category` and `float -> int64` casts.
- Guard unchanged in spirit: only `evaluate --final` reads `test-v2`; development loaders return `dev` and
  `exposed-v1` rows only and refuse a `test-v2` case; reports label exposed-v1 as "development and diagnosis
  only". **`test-v2` is opt-in**: the default `--splits` is `dev,exposed-v1`, so no ordinary run measures it.
- Do not run `test-v2` until the models/constants are frozen for the claim.
  To run it later (about 44 of 49 points fit under a 2.5 GiB cap with `--max-size 10000000`):
  ```
  nexus-calibrate-machine                       # fix the machine profile BEFORE; do not recalibrate afterwards
  python -m benchmarks plan --suite full --splits test-v2 --mem-limit-gb 2.5 --max-size 10000000
  python -m benchmarks full --splits test-v2 --mem-limit-gb 2.5 --max-size 10000000 --no-report
  python -m benchmarks status benchmarks/results/full          # counts only for test-v2
  python -m benchmarks evaluate benchmarks/results/full --final --reason "<why now>"   # logged; use once
  ```
  Each `--final` run appends to the access log. Re-running with changed models after seeing the result burns
  the split; create `test-v3` instead.

### read_csv engine check
- **The benchmark and the NEXUS model both assume the default C engine.** `pd.read_csv(path)` resolves to
  `CParserWrapper` here (pandas 3.1.1); pyarrow is not installed, so no pyarrow scenario exists and none was
  needed. The engine is now recorded in every result row (`read_csv_engine`, `read_csv_text_dtype`), and a test
  fails loudly if pandas' default engine ever changes or a suite source passes `engine=`.
- The model has no engine awareness: `pd.read_csv(f, engine="pyarrow")` would be estimated with C-engine
  numbers (and the analyzer ignores the kwarg). A pyarrow scenario should be added when pyarrow is available,
  together with a model decision; not changed here.
- With pandas 3, text columns come back as `str` (python-backed string dtype), although the benchmark's
  generated frames use `object`; read_csv outputs are therefore not the same dtype as the other operations'
  inputs (relevant to the read_csv RAM under-prediction; unverified).
- **Parse throughput (plausibility check, small-suite files, this machine, 16 logical CPUs):**

| scenario | 300k rows | 1M rows | 3M rows | wall / CPU time, 1M rows |
|---|---|---|---|---|
| numeric (7 cols) | 1082 MB/s | 1391 MB/s | 1380 MB/s | 0.17 s / 0.33 s (CPU/wall 2.0); 259 MB file: 0.23 s / 1.06 s (4.5) |
| mixed (int/float/text/category/date) | 199 MB/s | 181 MB/s | 178 MB/s | 0.70 s / 0.88 s (1.3) |
| strings (4 text columns) | 174 MB/s | 144 MB/s | 131 MB/s | 0.76 s / 0.77 s (1.0) |

  The 1.1-1.4 GB/s numeric figure looked too fast for a single-threaded parser; re-timing a 259 MB numeric file
  standalone gave 0.23 s wall but 1.06 s CPU, so the C engine in this pandas build **uses several threads** for
  numeric content, while string-heavy files run single-threaded (CPU/wall 1.0). Parse throughput therefore
  depends on dtype mix and on core count, which no single `csv_parse_bps` (calibrated at ~485 MB/s on a mixed
  100 MB file) can capture: a data-dependent time error, not a calibration error.

### Diagnosis, preliminary (small suite only; superseded by "Full-data diagnosis" below)
`benchmarks/diagnose.py` (new; tests use synthetic data with known structure) builds the per-point
predicted/actual tables, log-log slopes of time and RAM versus n, and a rule-based structural vs data-dependent
classification (rule and thresholds in its docstring and in `findings.md`).
**`docs/benchmarks/full-v3/findings.md` was not produced** (full-run results unavailable, see above). To
validate the tool on real data I ran it on what exists: the 87 dev points of the small suite (3 sizes
300k/1M/3M, scored with the current calibration): `docs/benchmarks/small-diagnosis/findings.md`. It contains no
exposed-v1 points, so everything below is **preliminary**: 3-5 scenarios per operation, one data parameter varied
at a time, and a median of 1-3 valid points per scenario.

Two kinds of "data-dependent" need separating, and the automatic rule cannot: an error that depends on a feature
Tier 0 *already has* (dtype mix, shapes, file size) is a **formula** problem fixable without new statistics; one
that depends on a quantity Tier 0 cannot see (cardinality, duplicate fraction, key overlap/fan-out, which columns
are aggregated, text content) needs **Tier 1 statistics or a Tier 2 dry run**.
Folds below are median predicted/actual per scenario on the log scale (+ over, - under):

| operation | main error | verdict | evidence (dev, small suite) |
|---|---|---|---|
| merge | RAM over x2.8..x5.8 | **structural** (formula) with an output-size component | four variants (1:1, 10% overlap, fan-out 3, left join) are +4.5..+5.8 regardless of overlap or join type; many-to-many, the one with the largest output, is the least wrong (+2.8). Per-scenario spread is only x1.3, but all five variants use right = n/2, so overlap/fan-out are under-sampled. The default output-rows prior (max of the two sizes) is the suspect |
| sort_values | RAM over x2.3 | **structural** | +2.26 (int key), +2.46 (int+float), +2.25 (string key): identical regardless of key dtype or data; the "peak ~ input bytes + indexer" formula is wrong. Time slope 1.23-1.30 vs 1.04-1.07 modelled: superlinear scaling, also structural |
| drop_duplicates | RAM over x1.6; time scaling | **structural** (dtype weights + exponent) | RAM +1.6/+1.4 (mixed), +2.7 (strings), -1.2 (numeric): depends on dtype mix, which Tier 0 sees. Time slope 1.18-1.28 in every scenario vs 1.0 modelled (hash tables outgrow cache); duplicate fraction changes neither (consistent with the Phase 3b finding) |
| groupby | RAM +1.3..+4.1; time +6.9 / -1.7 | **data-dependent** (cardinality, aggregated columns) | folds change sign with key cardinality: low-cardinality string key +2.5 RAM / +6.9 time, high-cardinality -1.0..+1.7 RAM / -1.7 time, numeric-all-columns +4.1. The rule labels RAM "structural" (spread x1.6 is below its x2 threshold with only 3 scenarios); the raw scenario folds say otherwise. Needs group count (Tier 1) and the aggregation target |
| read_csv | RAM under -1.6..-2.9; time sign flips | RAM **structural**, time **data-dependent** | RAM under-predicted in all three scenarios (numeric -1.6, mixed -2.7, strings -2.85). Time: numeric +2.8 (faster than modelled: multithreaded parse), mixed -2.7, strings -3.4; the sign follows dtype mix, so a header/first-rows sniff (Tier 1) is the fix. Likely contributing: pandas 3 returns `str` dtype, not `object` |
| astype | RAM under -1.6..-3.0; time +1.4..-2.9 | **data-dependent** (cardinality) | category conversion of a high-cardinality string column is -3.0 (down to -4) vs -1.55 for low cardinality (prior assumes 10% distinct); time flips sign (+3.4 low-card, -2.9 high-card) |
| concat | RAM +2.0 mixed, -1.2 numeric | **structural** (text weighting) | the text-dtype frames are over-predicted ~2x, numeric slightly under; dtype is visible at Tier 0 (shared strings make deep bytes overstate RSS). Time slope 1.21 vs 1.0 |
| matmul | no dominant error at d=1000-3000 | none yet | -1.04 RAM, -1.08 time; time slope 2.34 vs 3.0 modelled (BLAS efficiency rises with d), one scenario only |
| np.sort | not assessable | n/a | all small-suite points fall under the 32 MiB floor; needs the 5M+ element points |

Overall: **structural** errors dominate RAM (merge, sort_values, drop_duplicates, concat, read_csv) and the
superlinear time scaling (drop_duplicates, sort_values, concat, high-cardinality groupby); these are Tier 0
formula problems that more statistics will not fix by themselves. **Data-dependent** errors are groupby,
astype and read_csv time (cardinality, dtype content): those are the Tier 1 / Tier 2 targets. This must be
re-done on the full dev + exposed-v1 data (more scenarios and sizes up to 30M, which will test the slopes).

### Full-data diagnosis (dev + exposed-v1; `docs/benchmarks/full-v3/findings.md`)
- [x] `migrate-exposed` (52 actuals / 48 predictions moved, `sealed/` now empty), `scrub-logs` (48 lines
  redacted), `diagnose` run. **Verification:** a scan of every file under `benchmarks/results/full` finds no
  test-v2 case name (test-v2 was never run); exposed-v1 ids occur only in `actuals.csv`/`predictions.csv`
  (both carry a `split` column) and in `run.log`, where lines are reduced to id, status and elapsed time.
  `report.md`, `points_joined.csv`, `metrics_*.csv` and the figures are dev-only (84 points).
- Data: 84 dev + 52 exposed-v1 points, 124 measured, 12 skipped by the 2.5 GiB cap (all at the largest sizes
  of the heaviest scenarios). Sizes reach 10M rows only for astype, drop_duplicates, groupby (cheap scenarios),
  sort_values, concat, np.sort; **merge, read_csv, high-cardinality groupby/astype stop at 3M**, so their
  slopes rest on two points. The predictions come from the current models (`src/` is unchanged since the run's
  commit cc45596).
- **Fixed during this step:** `migrate-exposed` appended current-schema rows (41 columns) under the old header
  of `actuals.csv`/`predictions.csv` (39/35 columns, written before `read_csv_engine`/`read_csv_text_dtype`
  existed), which made both files unreadable. `maintenance.upgrade_header` now rewrites a file under the
  current header, decoding each row by its own width, and `migrate-exposed` calls it. Row counts verified
  (136 actuals, 124 predictions).
- The `diagnose` auto-rule is only a first pass. It compares bias with scenario spread and therefore calls
  groupby time "structural" (bias x3.7 > spread x2.8) although the per-scenario fold flips sign with key
  cardinality. The classification below is from the per-scenario folds (median over sizes) and takes the rule's
  output as one input.

Median fold per scenario (+ over, - under) and the log-log slope of actual time (predicted slope is ~1 for every
operation except matmul, where it is 3; full per-scenario slope table in `findings.md` section 2):

| operation | RAM | time | time slope (actual) | classification (full data) | change vs small suite |
|---|---|---|---|---|---|
| merge | +1.7..+7.7 (1:1 +5.4, overlap10 +7.7, left +6.7, fan-out3 +4.6, fan-out4 str +7.2, many-many +2.8, outer +1.7) | +1.1..+3.2, outer -2.5 | 1.23-1.50 | RAM: **structural over-prediction (~x5) plus data-dependent** (output size: predicted value is constant across scenarios while actual varies 84-310 MB at 3M rows); time: structural exponent | RAM "structural only" becomes "structural + data-dependent": the small suite had every variant at right = n/2 and hid the spread (x4.5 across scenarios, not x1.3). Time slope is 1.3-1.5, not 1 |
| sort_values | +2.27..+2.46, all dtypes | -1.4..-1.8 numeric/datetime, +1.4..+1.8 string | 1.35-1.40 | **structural** (constant RAM factor x2.3, spread x1.04; superlinear time) | unchanged. Time sign differs by dtype, which Tier 0 sees (formula, not statistics) |
| drop_duplicates | mixed +1.6, strings +3.1, numeric -1.04, nulls -1.00, subset +1.6 | -1.1..-2.1, strings +1.0, **subset on one low-card string column +14.6** | 1.24-1.45 (1.05 for subset) | RAM **structural** (dtype weights). Time: **structural exponent** (slope 1.4, numeric 10M is -4.4) plus **data-dependent** for `subset=` on low-cardinality keys (cost follows distinct count, not rows) | time slope higher than 1.18-1.28 seen at 3M; the subset scenario is new evidence of a data-dependent component |
| groupby | +1.3..+7.4 (cat key zipf +7.4, int +4.1, str low-card +2.6, two keys +1.5, str high-card +1.3) | +6.3 low-card, +9.3 zipf, **-2.0 high-card** | 0.83-1.07, high-card 1.52 | **data-dependent** (group count, aggregated columns, key distribution) | unchanged verdict, stronger evidence: time sign flips with cardinality, and 3 of 5 scenarios over-predict RAM by >= x2.5 |
| read_csv | -1.4..-2.8, all negative | numeric +2.9 (wide), strings -3.2, mixed -2.7, nulls -1.9 | 0.87-1.09 | RAM **structural** (constant under-prediction); time **data-dependent on dtype mix** (sign follows content, throughput 150-1460 MB/s) | unchanged. wide_numeric and nulls scenarios confirm; time is linear in n (slope ~1.0) |
| astype | plain numeric casts -1.00 (exact), to-str -1.2..-1.6, to-category -1.5 (low-card), -2.1 (zipf), -3.0 (high-card) | to-str +1.4/-1.4, category +3.2 low-card/+2.9 zipf/-2.5 high-card | 0.98-1.02 (1.48 high-card, 2 points) | RAM: numeric casts correct; to-str **structural** (text object overhead); to-category **data-dependent** (cardinality). Time: category **data-dependent** (sign flips) | refined: the single "data-dependent" label split by target dtype |
| concat | text frames +2.0..+2.1, numeric -1.2 | -1.4..+1.9 | numeric 0.99, text/multi-frame 1.16-1.42 | RAM **structural** (text weighting, size-independent); time mild superlinear exponent for text frames | unchanged; the dev/exposed bias gap (1.28 vs 2.10) is a scenario-mix effect, not a size effect |
| matmul | -1.02..-1.06 | -1.1..+1.07 | 2.68-2.77 (model 3.0) | no dominant error (2 scenarios) | unchanged; slope < 3 is BLAS efficiency rising with d, absorbed by calibration in the measured range |
| np.sort | -1.00 | +1.2 | 1.09-1.19 | no dominant error | assessable now (5M/10M points): RAM exact, time slope slightly above the modelled 1.06 |

Scaling: actual time is superlinear (slope 1.3-1.4) for sort_values, drop_duplicates, merge and concat, against a
modelled ~1.0-1.06; linear for astype, groupby (except high-cardinality, 1.5) and read_csv. Because the size trend
of the fold is -0.3 to -0.4 per decade for sort_values and drop_duplicates, **errors are smallest at small n and
grow in the direction of under-prediction exactly where OOM and long-runtime risk matters**. RAM slopes are ~1.0 for most scenarios. Slopes of 0.17-0.66 sit on 2-3 points near the 32 MiB floor
(baseline dominates; not sub-linear memory). Two three-point scenarios well above the floor are also below 0.9
(drop_duplicates/strings 0.85, groupby/two_keys 0.82); they are unexplained here and not interpreted.

Caveats: 2-3 sizes per scenario (merge/read_csv: two), one machine, one pandas/numpy build; exposed-v1 points
are shown labelled and are for diagnosis only, never a final claim.

### Next steps
1. Phase 4 candidates, in order of leverage on the evidence above: (a) Tier 0 formula fixes that need no
   statistics: merge RAM level, sort_values RAM factor, concat/drop_duplicates text weighting, time exponents
   (~1.3-1.4) for sort/dedup/merge/concat; (b) Tier 1 statistics where the error follows data content: group
   count / distinct count (groupby, astype to category, drop_duplicates with subset), key overlap and fan-out
   (merge), dtype mix of a file header sample (read_csv time).
2. Keep test-v2 sealed until models are frozen; any model change after seeing these diagnoses is fine, but the
   final claim needs the sealed split.
3. Tooling follow-up (not done here): `python -m benchmarks status` labelled the exposed-v1 rows still in
   `sealed/` as "test-v2 (count only)" and, after migration, counts them under "dev". The run itself never
   measured test-v2, but the label is misleading and should be fixed in `benchmarks/__main__.py`.


## Phase 4a: structural Tier 0 fixes

Scope: fix the **structural** RAM errors found in Phase 3d, from how pandas/numpy implement each
operation. Rules: derive from the implementation (source read, isolated allocation probes), do not
fit constants to benchmark points; develop against `dev`, validate on the held-out `exposed-v1`
(never a final claim); keep ranges honest; `test-v2` stayed sealed and was not run. **Time models
were not changed** (step 6, see below).

- [x] 0. Memory-pressure check. `nexus.measure` now records available RAM (start, minimum), page faults
  (all/major) and swap rise per run; `python -m benchmarks.pressure` screens a results directory.
  Report: `docs/benchmarks/tier0-v2/pressure.md`.
- [x] 1. sort_values RAM. [x] 2. merge RAM as a function of output rows. [x] 3. read_csv RAM (+ regression
  test). [x] 4. astype to-str / to-category. [x] 5. concat / drop_duplicates string sharing.
- [x] 6. Time models: left unchanged, with evidence (below).
- [x] 7. `python -m benchmarks status` shows dev, exposed-v1 and test-v2 separately (grouped by `split.json`,
  not by a stored column).
- [x] 8. Before/after on identical measurements: `docs/benchmarks/tier0-v2/before_after.md` (+ CSVs and
  `points_ram.csv`). Probe scripts: `docs/benchmarks/tier0-v2/probes/`. Lint/tests pass on Windows.

### Method note: before/after is scored on the SAME measurements
Actuals are independent of the models, so instead of re-measuring (27 min, and ambient time noise of
+-40% between sessions would blur the comparison) the old `actuals.csv` was kept and only the Tier 0
predictions were re-run (`benchmarks/results/tier0-v2`, 4.5 min, all 136 dev + exposed-v1 points;
`tier0_compare` asserts the time predictions are identical before/after). To re-measure everything
with the new instrumentation (about 27 min; close other programs, >= 6 GiB free so the pressure screen is
clean):
```
python -m benchmarks full --out benchmarks/results/full-v4 --mem-limit-gb 2.5 --max-size 10000000
python -m benchmarks status benchmarks/results/full-v4
python -m benchmarks.pressure benchmarks/results/full-v4
python -m benchmarks.maintenance scrub-logs benchmarks/results/full-v4
python -m benchmarks evaluate benchmarks/results/full-v4
```

### Step 0: memory pressure (details in `pressure.md`)
No swap/pagefile rise at any of 142 re-measured points; available RAM never below 876 MiB. 12 of the 33
points at 10M rows or > 1 GiB were flagged (all in drop_duplicates / sort_values / concat, measured while
2-4 GiB were free); the RAM values do not change with it (-1%..+4%). Time did: the flagged session was
uniformly 1.28x slower than the original run (flagged and unflagged points alike), 10M points about +15%
beyond that, and unflagged sessions still differ by up to 40% for the same point. **The super-linear
slopes survive the exclusion of suspect points** (sort_values 1.30-1.58, drop_duplicates 1.16-1.37 on
unflagged points; in-process primitives with no pressure possible: argsort 1.34, duplicated 1.35,
gather 1.61) and are a cache-hierarchy effect of the working set, not paging and not a complexity class.
Windows has no per-process hard-fault counter, so paging was only observable through available RAM,
pagefile use and the soft-fault ratio.

### What each model now says (derivations are in the model docstrings)
| operation | mechanism (pandas 3.1) | Tier 0 range | verified with isolated probes |
|---|---|---|---|
| sort_values | peak = max(nargsort temporaries: 5 x int64 + 2 masks; take: **shallow** copy of all columns + int64 indexer + int64 index). Object columns copy 8-byte pointers: the string payload (deep bytes) is never copied, which is why the peak was ~84 B/row for every key type | low = -2%, expected = max of the phases, high = both phases + text-key tables | 8..168 B/row frames: take phase within 0.5%; single-key phase 41.2 vs 42; text multi-key adds ~5 B/row per key (measured) |
| merge | output rows M is an explicit input (`features["out_rows"]`, `out_rows_source`). Phase 1 = presized hash table (`min(max(nl, nr), 2^20+7)` entries, whatever the distinct count) + codes + indexers; phase 2 = both indexers + M x (moved bytes of both sides); pandas skips a side's copy when its indexer is a range | M: semantic floors (a left join keeps all left rows ...) + the unchanged 0.1x/1x/4x prior; low assumes the left copy is elided; Tier 1 replaces M | 0.82-1.05 vs formula when the elision matches; the presized table explained a 23 MiB gap |
| read_csv | not the frame size: peak ~ 1.6 x file + 13.5 B/field + 6 B/row (+ a new 16-byte-class `str` per text cell; de-duplication only per chunk). A chunked (no concat) read peaks at 13-73 B/row vs 71-384 for the default | file bytes only: bytes/field w in 2..24 (2.4x..11.4x the file), +-20% probe band | width sweep 1.56 B per file byte, column sweep 21.3 B/field; all-distinct 4 x 12-char text 384 vs 401 from the formula; +-20% overall |
| astype -> str | new `str` objects: 8 + pymalloc class16(41 + len); integers add an object-int temporary (8 + 32 B/row); float/datetime do not | length 1..20 (int) etc., expected = geometric middle; `str_len` (Tier 1) collapses it | 7 int widths, 2 float, datetime: 64.3/90.8/96.4/96.4/112.5/112.5/112.5 vs 64/96/96/96/112/112/112 |
| astype -> category | factorize + code remap; per-row cost independent of n | low = few distinct (24 text / 16 numeric B/row), high = all distinct (83 / 59), expected = geometric middle | 3 sizes (1M/2M/4M) x 3 cardinalities; **mid cardinalities are not linear in U/n** (documented) |
| concat | `np.concatenate` of shallow bytes + int64 index (+12 B/row measured incl. a transient; 0 with `ignore_index`) | low = moved, expected = + index, high = 2 x moved + index (dtype unification) | numeric exact (`moved + 12`); mixed frames 4-13% above |
| drop_duplicates | factorize per key (8 B/row codes kept, presized table), id fusion (+ compress step when the distinct-count product can exceed 2^63), `duplicated` table, mask/take; **each key column holding a null adds one int64 array** (`maybe_lift`) | distinct fraction 0..1, null columns 0..all nullable dtypes (Tier 0 sees dtype), +-20% formula band | 3-key numeric/text 67.1/66.9 vs 67.0; 4+ keys needed the compress step; nulls added 47.9 / 47.8 B/row = 8 x 6 columns at n = 1M / 2M |

Descriptor change: `FrameDescriptor.shallow_bytes` / `moved_bytes` (what a take/concat/filter copies);
deep `nbytes` is no longer used by those models. Tier 1 hooks are explicit features set to `None` at
Tier 0: `out_rows`, `distinct_fraction`, `key_distinct_fraction`, `null_key_columns`, `str_len`,
`n_rows/n_cols/text_cols/str_chars/unique_fraction` (read_csv). The "shared string objects" question
resolved differently than assumed: for take/concat/mask the string objects are shared *by construction*
(pointers are copied), so no sharing feature is needed there (probes: shared vs unshared strings gave
identical peaks); the data-dependent quantity is the distinct count that sizes hash tables, which is the
Tier 1 feature above. Where objects ARE created (read_csv, astype to str) the model uses the new-object
size.

### Before / after, RAM, same measurements (valid points only; bias = median expected/actual)
| operation | dev bias | dev median err | dev coverage | exposed-v1 bias | exposed median err | exposed coverage |
|---|---|---|---|---|---|---|
| sort_values | 2.28 -> 1.01 | 128% -> 1% | 0% -> 100% | 2.27 -> 1.01 | 127% -> 1% | 0% -> 100% |
| merge | 5.22 -> 2.03 | 422% -> 103% | 70% -> 90% | 4.45 -> 1.04 | 345% -> 41% | 50% -> 100% |
| concat | 1.40 -> 0.96 | 58% -> 4% | 50% -> 100% | 2.10 -> 0.93 | 110% -> 7% | 0% -> 100% |
| read_csv | 0.38 -> 1.10 | 62% -> 10% | 100% -> 100% | 0.64 -> 1.87 | 36% -> 87% | 100% -> 100% |
| astype | 0.62 -> 1.00 | 38% -> 12% | 89% -> 100% | 0.83 -> 1.10 | 17% -> 10% | 86% -> 100% |
| drop_duplicates | 1.57 -> 1.14 | 57% -> 14% | 100% -> 100% | 1.54 -> 0.70 | 54% -> 30% | 100% -> 100% |
| groupby, np.sort, matmul | unchanged (not in scope) | | | | | |
| ALL (dev / exposed-v1) | 1.57 -> 1.04 | 64% -> 8% | 76% -> 98% | 1.05 -> 1.00 | 52% -> 10% | 67% -> 100% |

Share of valid actuals above `high` (the dangerous direction): 2% -> 0% on both splits. Mean range
width: dev 1.86 -> 1.71, exposed 1.73 -> 1.53 (ranges did not widen overall; per-operation widths in
`before_after.md`).

### Which structural errors went away on BOTH dev and exposed-v1
- **Gone on both:** sort_values RAM (x2.3 over -> within 1%), concat RAM (x1.4 / x2.1 over -> -4% / -7%),
  the read_csv under-prediction (x0.38 / x0.64 -> now over; two of the three new regression files,
  all-distinct strings at 7.5x and one-digit ints at 5.8x the file size, exceed the first-draft `high` of 5x), astype to-str.
- **Constant fixed, remainder is data-dependent (Tier 1):** merge (x5.2 / x4.5 -> x2.0 / x1.0; the rest is
  the unknown M and the left-copy elision, e.g. dev `left_1to1` still x3.3 and exposed `outer_overlap50`
  x0.62 under), astype to-category (the range now brackets all points; expected still x0.6-1.6 by
  cardinality), drop_duplicates dev (x1.57 -> 1.14).
- **Did not go away / worse on one split:** drop_duplicates on exposed-v1 (bias 1.54 -> **0.70**, median
  error 30%): `expected` under-predicts the null-heavy `realistic_nulls` and the high-survivor
  `subset_i0_s0_lowcard` scenarios; all points are inside the range (coverage 100%, none above `high`).
  read_csv on exposed-v1 is over-predicted x1.87 (x2.2 for `wide_numeric`, x1.9 for dev `numeric`): the
  unknown field width puts `expected` at 4.4x the file while float-heavy files are 2.0-2.3x; Tier 1 (a
  header sample) is the fix. groupby (x2.6 dev / x1.5) is untouched and data-dependent.

### Honest notes
- **The null-lift term in drop_duplicates was triggered by an exposed-v1 failure**: the null-heavy
  `realistic_nulls` points were under-predicted after the first revision. The mechanism was then read from
  `get_group_index` and verified with an isolated probe on synthetic frames (47.9 B/row = 8 x 6), not fitted
  to those points; but exposed-v1 is no longer a clean hold-out for that scenario, and its validation rests
  on the probe. `test-v2` has no such exposure.
- Coefficients that are measured, not derived from pandas source: read_csv (1.6 / 13.5 / 6), the multi-key
  text sort (45 + 5 per key), the category extremes (24/83, 16/59), concat's 12 B/row index and the
  +-20% / -2% error bands. All come from isolated probes (scripts in
  `docs/benchmarks/tier0-v2/probes/`), none from benchmark points, each stated in its docstring with the
  probe values. The mechanism behind read_csv's second copy (chunk concatenation) is inferred, and a
  drop_duplicates under-prediction at n = 1M (+18% at 9 keys, +5% at 2M) is unexplained and covered by the
  band.
- Ranges: none was narrowed below its probe error band. sort_values' range is narrow (derivation exact);
  merge, read_csv, astype and drop_duplicates stay wide because Tier 0 genuinely does not know M, the field
  width, the cardinality or the distinct count.
- Out of scope and unchanged: all time models, groupby, matmul, np.sort. `test-v2` was not touched.
- Fixed on the way: `python -m benchmarks status` (grouped by `split.json`); `ResultStore` upgrades an
  older header automatically (the Phase 3d corruption cannot recur).

### Step 6 (time models): why they were left alone
The evidence for a different complexity class does not survive. Slopes stay at 1.2-1.6 with suspect points
removed, but the same slopes appear for in-process primitives where pressure is impossible, because the
per-element cost rises as the working set outgrows the caches (argsort 21 -> 92 ns/element from 125k to 8M
rows). sort_values is already modelled as n log n (which explains ~1.05 of the 1.3-1.5 observed); hash
operations are O(n) by algorithm. A working-set-dependent cost needs machine-specific breakpoints
(calibration, Phase 6); an exponent fitted to three sizes would be the forbidden tuning.

### Next steps
1. Tier 1 statistics, now with explicit feature slots: distinct counts per key column and per row
   (drop_duplicates, groupby, astype category), output-row estimate from key overlap/fan-out and copy
   elision (merge), header/row sample for read_csv (rows, columns, text columns, string length), null counts
   per key column, integer string length for astype.
2. Phase 6 calibration: a working-set-dependent time cost (cache breakpoints) and re-validation of the
   error bands on a clean machine; re-run the full benchmark (command above) so the pressure screen covers
   the original 136 points.
3. groupby RAM (x2.6 dev) was not part of this phase; derive it the same way (hash table by distinct keys,
   result frame, aggregation temporaries).
4. When the models are frozen: run `test-v2` once (procedure in the Phase 3d notes).


## Phase 4b: Tier 1 data statistics

**Status: implemented and evaluated on dev. The held-out check (`val-v3`) was then run and read; see Phase 4b.2 below: it found failures, and val-v3 is dev data from split version 4 on.**
Everything below that says "dev" was available while the models were built and tuned; the held-out
check on val-v3 is still to be run by the project owner (command at the end). `test-v2` stayed sealed.

- [x] 0. Split hygiene: `split.json` is now version 3. exposed-v1 is **dev** (its list is kept as
  `provenance`); a new held-out `val-v3` (36 cases, seeds >= 301, no non-default generator value, join
  ratio or array dtype/pattern shared with dev or test-v2; tests pin it) is frozen with a digest. The runner
  writes val-v3 to `<results>/validation/` and logs only id/status/elapsed; `status` shows it as "count only";
  `evaluate --val --reason "..."` is the only reader and logs every use in the Test-split access log below.
  Tests: non-overlap of configurations, seeds and parameter values, protected-case refusal in development
  loaders, tokens bound to their group, redaction of runner logs (also on harness errors).
- [x] `nexus/stats.py` (Tier 1 statistics) and `Tier1Context` / `tier1_features` in the model API; the pipeline
  calls them at `tier >= 1`, falls back to Tier 0 on any failure, a too-small sample or an exhausted
  budget, and records `tier1: {used, reason | sample, confidence, method, stats_s}` in the logged features.
- [x] Tier 1 for astype (category cardinality; string-object sizes), groupby (group counts, aggregated
  columns), merge (output rows, overlap, copy elision), drop_duplicates (survivors, key distinct counts, null
  key columns), read_csv (rows, columns, field width, string uniqueness).
- [ ] **Not done:** DataFrame block layout (the `consolidated` flag exists but no probe showed an effect on a
  copy-like peak; the 4a probes found `moved bytes + indexer` exact), and the shared-string *feature*: see below.
- [x] Evaluation: `benchmarks/tier1_compare.py`; dev report in `docs/benchmarks/tier1-dev/`; `evaluate --val`
  includes the same comparison for val-v3.

### The statistics (what each one is, what bounds it, what it costs)
| statistic | method | interval | cost |
|---|---|---|---|
| distinct count (groupby groups, category cardinality, per-key tables) | stratified row sample (<= 200k, time-fitted by a timed pilot) -> Chao1 point estimate | lower = distinct seen; upper = seen + unseen rows allowed by the Good-Turing missing-mass bound (McAllester-Schapire, 95%); complete = exact | 7-15 ms (ints, 200k rows) |
| distinct rows / survivors (drop_duplicates, multi-key groupby) | same on row hashes (`hash_pandas_object`; categorical columns hashed by code) | same | 40 ms at ~25k rows x 9 columns |
| null key columns | float/datetime columns scanned completely (a single null makes pandas lift the column); other columns sampled, `possible` when the sample shows none | Wilson for fractions | 2-3 ms per 10M floats |
| merge output rows, overlap, key uniqueness | **coordinated key-hash sampling** of both sides (same hash predicate: sampled keys have all rows on both sides) + exact counts of up to 64 heavy keys found in a 100k-row sample (skew-aware) | Horvitz-Thompson variance + rule-of-3 for unseen heavy light keys; semantic floors (left join >= n_left) | 80-180 ms at 2M-15M scanned rows; text keys only up to 400k rows |
| read_csv shape | head 1 MiB + 3 seeked 256 KiB chunks (<= 1.75 MiB read): rows from line lengths, columns, text columns, string length, per-**parser-chunk** string uniqueness | line-length min/max over chunks; Chao1 at chunk scale | 10-40 ms |
| text columns | mean string length (CI), share of repeated values that reuse one object (object ids, read-only) | normal CI | 6-16 ms |
Every function takes a `Deadline`; none writes to or reorders the user's data (a test compares the frame
before/after). Estimator validation on synthetic data with known truth (`tests/test_stats.py`, plus the
scratch runs in the commit): the distinct interval contained the truth in 9/9 distributions (uniform from 12
to 5M distinct, zipf, heavy-tailed mix); Chao1 under-estimates skewed columns about 2x; the upper bounds are
loose where the sample cannot rule out rare unseen values (e.g. 12 groups of 5M rows -> upper bound 103k),
which costs little RAM; join output rows were within 1-5% for uniform fan-out and 0.8% for zipf after the
heavy-key correction (without it the zipf interval missed the truth by 2.6x).

### What Tier 1 changes in the models
- **groupby** was still the unverified first-draft model; it is now derived (probes `p_gb*.py`): the peak is
  the key factorization (same curve as `astype("category")`: text 24 -> 83 B/row, numeric 16 -> 58 as groups/rows
  goes 0 -> 1; categorical keys ~10 B/row) or, at high group counts, the result frame (48 + 8 x columns B/row at
  G = n); value columns do not matter below that. So **Tier 0 groupby changed too** (first-draft bias in 4a: 2.57 dev / 1.53 exposed-v1; now 1.49 on all of dev).
- **astype -> category** uses the same curve at the estimated distinct fraction and its bounds (x0.8 / x1.25 for
  the n-dependence seen at n = 1M/3M/6M); **-> str** uses the sampled pymalloc class sizes and the cached-int share.
- **merge**: `out_rows` (from the 4a explicit input) and the copy-elision flag now come from the key sample; added
  from the source and dev: the sort-based non-unique-right path, a hash engine over the **left** keys for
  `how="right"`, and +24 B per output row for `how="outer"` (key coalescing). These two also change Tier 0.
- **drop_duplicates**: survivors, per-key distinct (table sizes, the 2^63 id-compress test from the sum of
  log2 distinct) and **null key columns** come from data; the null term was the 4a under-prediction.
- **read_csv**: `parse_peak_bytes` with measured rows/columns/text columns/string length and the parser-chunk
  uniqueness; unusual options (`sep`, `usecols`, `dtype`...) stay at Tier 0.
- **Time**: the first attempt gave Tier 1 a narrower band (0.5x..2x of expected, chosen a priori from the ~40%
  session variance). On dev it cut time coverage from 94% to 69% and put 13% of actuals above `high` (read_csv time
  coverage 12%): the first-draft time formulas are biased by 0.4x-2.8x, more than the variance. It was **reverted**:
  Tier 1 keeps the Tier 0 band (0.25x..4x, far wider than the measured variance) until the time models are
  calibrated. So Tier 1 does not improve time estimates; stated plainly.

### Dev: Tier 0 vs Tier 1 (RAM; `docs/benchmarks/tier1-dev/tier1_vs_tier0.md`; 109 valid points)
Under-prediction (actual above `expected`) and over-prediction are reported separately in the full tables
(`under_share/under_fold`, `over_share/over_fold`, `above_high`, `below_low`).
| operation | bias T0 -> T1 | median err | coverage | width (mean (high-low)/expected) | actual above `high` (dangerous) |
|---|---|---|---|---|---|
| groupby | 1.49 -> 0.89 | 0.49 -> 0.14 | 100% -> 90% | 1.71 -> 0.84 | 0% -> 10% (1 of 10) |
| merge | 1.79 -> 1.04 | 0.79 -> 0.06 | 93% -> 93% | 3.67 -> 0.56 | 0% -> 0% |
| read_csv | 1.57 -> 1.22 | 0.57 -> 0.22 | 100% -> 100% | 2.65 -> 0.59 | 0% -> 0% |
| astype | 1.00 -> 1.00 | 0.12 -> 0.01 | 100% -> 94% | 1.10 -> 0.79 | 0% -> 6% (1 of 16) |
| drop_duplicates | 1.08 -> 1.09 | 0.17 -> 0.11 | 100% -> 100% | 1.01 -> 0.73 | 0% -> 0% |
| sort_values, concat, matmul, np.sort | unchanged (no Tier 1 statistics apply) | | | | |
| **ALL** | 1.01 -> 1.00 | 0.08 -> 0.06 | 99% -> 97% | **1.48 -> 0.72** | **0% -> 2% (2 of 109)** |
Tier 1 was used on 100% of drop_duplicates, groupby, merge and read_csv points (81% of astype: numeric casts have
no statistic), narrowed the range on 57% of all points and widened it on 1%. Over-prediction on dev is mostly gone
for groupby/merge (over_share 0.80 -> 0.40 and 0.86 -> 0.79 at folds near 1.05); read_csv still over-predicts by 22%
(its `expected` is a point estimate whose probe error band is +-20%).
**Time (dev):** coverage 94% -> 95%, width 3.85 -> 3.85, median error 0.48 -> 0.48: no change, by design.
**Overhead (warm, per cell; budget 250 ms for Tier 0+1):** Tier 0 median 4 ms (max 17); Tier 1 median 22 ms, p90 109 ms,
**max 201 ms**, 0 of 124 over 250 ms (drop_duplicates 109 / 178 / 201 ms, merge 98 / 130 / 137, groupby 31 / 68 / 83,
astype 24 / 46 / 64, read_csv 22 / 27 / 30: median / p90 / max). Before time-fitting the row hash, 20% of
drop_duplicates calls exceeded 250 ms (max 1.2 s): a categorical column re-hashed its million categories on every call.

**Where Tier 1 made things worse on dev (9 points, 2 dangerous):** `astype/str_to_category_zipf` 1M (fold 0.71 -> 0.41,
actual 63 MB vs 26 MB expected) and `groupby/two_keys_mean_realistic` 1M (0.96 -> 0.61): both at n = 1M and both
about +33 MB above any probe-derived value, a fixed overhead I could not reproduce in isolated probes (the same
columns at 3M and 10M are within the range); both are "realistic" real-like-distribution frames. Of the other seven,
six are over-predictions that grew within the range (folds 1.16-1.22: the narrower Tier 1 range moved `expected` to the
curve while the actual sat 15-20% below it) and one (`astype/str_to_category_zipf` 3M, 0.63) is an under-prediction
that stayed inside the range.

### What was tuned on dev, and what is checked on val-v3
Tuned or chosen after seeing dev (so dev numbers above are not evidence of generalization): the factorize bands
(x0.8 / x1.25), merge's high band (x1.15) and its right/outer/non-unique terms (each found as a dev under-prediction,
then read from the pandas source and probed), the Tier 1 time-band reversal, the time-fitting of the hashing
samples, the skew-aware join estimator (first version missed a zipf case), and the stratified-sampler fix. Derived
from probes or source before looking at dev: the factorize curve, the result-phase formula, the null term, the
read_csv structure (4a). **val-v3 will check:** every claim in the table above, the under-prediction counts, the
widths and the overhead. Nothing was changed after looking at val-v3 because it has not been looked at.

### Run and evaluate val-v3 (project owner)
```
python -m benchmarks plan   --suite full --splits val-v3 --mem-limit-gb 2.5 --max-size 10000000
python -m benchmarks full   --splits val-v3 --tiers 0,1 --out benchmarks/results/val-v3 \
                            --mem-limit-gb 2.5 --max-size 10000000 --no-report
python -m benchmarks status benchmarks/results/val-v3          # counts only
python -m benchmarks evaluate benchmarks/results/val-v3 --val --reason "4b held-out check of Tier 1"
```
`plan` reports 105 points, 95 runnable under the 2.5 GiB cap (10 skipped). Expected time: about 28 min of measurement
(dev took 13 s/point) plus ~4 s/point for the two prediction tiers, plus a one-time generation of the ~100 cached
inputs (several minutes; the 10M-row string frames dominate): **plan on 45-70 minutes**. Close other programs (>= 6 GiB
free) and do not run tests meanwhile. The report is `benchmarks/results/val-v3/validation_report.md` (with the Tier 0 vs
Tier 1 comparison) and `tier1_val/`; tell me when it exists and I will look at it, once.

### Next steps
1. Read the val-v3 report; fix only what is **structural** and re-derive from the source; anything tuned afterwards needs
   a new validation group (val-v4), since val-v3 will have been seen.
2. The unexplained +33 MB at n = 1M for real-like frames; a fixed per-operation overhead term is the likely shape.
3. Phase 6: calibrate the time models (Tier 1 cannot narrow time until then) and the working-set-dependent per-element cost.
4. Wire `stats.text_profile` into a model that actually has a string-object term (read_csv/astype use their own samples);
   no RAM formula of a pointer-copy operation depends on object sharing, so the 4a "shared-string feature" has no consumer yet.


## Phase 4b.2: diagnose the val-v3 failures, repair Tier 1 ranges, fix the planner

**Status: done on development data; NOT validated.** val-v3 was read by the developer and a reviewer, so it
is dev from split version 4 on (reclassification recorded in the access log). The held-out check is the
new `val-v4` (40 configurations), **not run**. `test-v2` stayed sealed and unrun. Nothing below is a claim
of generalisation: the fixes were derived from the failures of val-v3 and checked against those same
points, so the "after" numbers on them are in-sample.

- [x] 0. Split version 4: val-v3 -> dev (kept as `provenance["val-v3"]`, 36 cases); new `val-v4` (40 configurations,
  seeds >= 401, no non-default generator value, join ratio or array dtype/pattern shared with dev incl. val-v3 or
  test-v2; tests pin it; same leak protection as val-v3). Families: astype -> category at card 6000 / 15000 / 40000 /
  150000 / 0.12 / 400 (long strings) and int -> category, float / int -> str; groupby low-cardinality text (3, 0.003),
  two keys (60, 6000), int 40000, zipf 1.5, 0.9; merge overlap 20-95% with fan-out 1.1-10 and right sides 0.15x-3x
  (inner / left / right / outer, zipf, text keys); drop_duplicates null-heavy full frame and subsets of float / text /
  category + datetime columns, wide numeric, no-null, int subset; sort_values, concat, read_csv, np.sort, matmul as
  regression families. The stored val-v3 rows were copied into `benchmarks/results/dev-v4-before/` (dev results +
  val-v3 actuals and the old predictions) with `maintenance migrate-val3`.
- [x] 1. Diagnosis: `docs/benchmarks/val-v3-diagnosis.md` (evidence per cause, probes in
  `docs/benchmarks/val-v3-diagnosis/probes/`). **Causes found:**
  1. *There is no fixed offset* (first-call overhead is below 0.5 MiB at n = 5k..200k). The "~35-40 MiB at n = 1M"
     (astype card12000, groupby `str_card0p04`, `two_keys_card800`, and the two 4b dev points) is a **missing formula
     term**: the hash table is presized for `min(n, 2**20 + 7)` entries and its pages become resident only when keys
     hash into them. Random strings touch all of it; the Phase 4a curve had been measured on sequential keys, which
     cluster into a few pages (same n and U: 48 vs 86 MiB). The Tier 1 statistics were right (distinct counts exact,
     sd <= 0.7% over 10 seeds).
  2. merge `inner_overlap25_fanout6`: the output-row estimate was right (3%); **a formula term was missing**: with
     non-unique right keys one factorizer sees both sides, so the table holds the union of the keys (+ sorters and
     counts). That is also why Tier 1 landed *below* Tier 0.
  3. drop_duplicates `null_heavy_full` 10M: **not a model failure.** My evaluator scored a kill by the *total-RSS* cap as
     an actual equal to the cap; the true incremental peak is >= 1.8 GiB (RSS at kill minus baseline), inside Tier 1's
     range. The defect was the planner, which admitted a point whose baseline + `high` exceeds the cap. The
     per-nullable-column cost is 8 B/row exactly, as modelled; the 8-13% under-prediction of wide frames at 0.5-1M rows
     (4a, unexplained) stays.
- [x] 2. Fixes (derivations in the docstrings, regression tests pinned to probes, `tests/test_hash_table_model.py`):
  `factorize_peak_bytes` (base + resident table pages + uniques; replaces the n = 2M `FACTORIZE_KNOTS` curve) for astype and
  groupby, `stats.hash_scatter` (khash string / int64 hash replicas, 9-11 ms) for the key layout, merge sort-path
  union table with `left_distinct` / overlap from `join_profile`. Validated on 12 + 11 isolated probes (held-out 11:
  random text 0.99-1.00, random ints 0.94-0.98, clustered keys 0.83-1.01 measured/model; it over-predicts clustered
  keys, never under-predicts by more than 1%); merge 27 probes 1.02 (0.83-1.17). Fitted constants: `CLUSTER_FILL`
  (3 probes), `COMBO_COEXIST` (4 probes), merge sort-path coefficients (27 probes): all from probe grids, none from a
  benchmark point.
- [x] 3. Range policy. **Criterion committed before any number was computed** (commit "Pre-register the Tier 1
  range-policy selection criterion"; `benchmarks/range_policy.py`): above_high <= 3% per point and <= 5% per
  configuration under leave-one-configuration-out, then the narrowest mean width. Candidates on dev (191 valid points,
  81 configurations; `docs/benchmarks/tier1-v2/range_policy.md`): **A** the model's own Tier 1 range: coverage 98.4%,
  above_high 0.5% (1 point; 1.2% of configurations), below_low 1.0%, width 0.65: admissible. **C** `[T1 low, T0 high]`:
  admissible, above_high 0.0%, but width 1.84 (2.8x wider). **B / D** (expected x per-operation residual quantiles
  q(1-a), q(a), a = 0.90-0.99, LOCO; D capped at Tier 0's high): not admissible (above_high 3.7-6.3%, per
  configuration 6.2-9.9%; the residuals of other configurations do not predict the next one's). **Winner: A.** So the
  policy did not change the range: the model fixes did (A on the old predictions: above_high 4.2%, 7.4% of
  configurations, width 0.72). `nexus.ranges` keeps the hook for C / D (empty table = A, inactive); if val-v4 breaks A,
  C is the fallback to try first. **Honesty:** A passes on data that informed the model fixes; the held-out result is
  what counts.
- [x] 4. Planner (`benchmarks/planner.py`; `full` predicts first, `--no-model-planning` restores the old rule): skip
  when `baseline + high > cap` (baseline = 100 MiB + 1.02 x estimated input bytes, a least-squares fit on the 218
  measured dev baselines: 55 MiB + 1.017x, residual p95 +23 MiB, max +44 MiB; `high` = Tier 1's if it used statistics,
  else Tier 0's). On the 241 existing development points (`docs/benchmarks/tier1-v2/planner.md`, cap 2.5 GiB): the one
  point killed by the cap (null_heavy 10M, planned 2.9 GiB) is skipped before running; **3 of 218 points that measured
  fine would now be skipped** (drop_duplicates `mixed_dup0` and `mixed_dup50` at 10M, planned 2.7 GiB, measured total
  2.0-2.1 GiB; read_csv `wide_numeric` at 3M, planned 2.7 GiB, measured 1.6 GiB): the price of using an upper bound.
  Points the old static rule skipped have no prediction and are unchanged.
- [x] 5. Time is coarse. Models untouched. The user-facing text and the report show time as a bucket (under 0.1 s,
  0.1-1 s, 1-10 s, 10-60 s, 1-10 min, over 10 min) with the measured variation (repeats of one point spread by a median
  of 9% and a p90 of 30% of the median, 156 points >= 0.1 s). On dev (140 valid time points, Tier 1) the expected
  bucket equals the measured one for 76%, is within one bucket for 100%, and the measured bucket lies inside the
  low..high buckets for 100%. **Phase 6 inputs (time model biases, val-v3 Tier 1, median expected/actual):** read_csv 0.36
  (under), groupby 2.24 (over), astype 2.20 (over), float32 matmul 2.84 (over; all matmul 2.19), concat 1.25; the
  first-draft Tier 1 time band is deliberately unchanged (0.25x .. 4x).
- [x] 6. Dev predictions re-run (actuals reused; `benchmarks/results/tier1-v2`, docs in `docs/benchmarks/tier1-v2/`).
  Tier 1 RAM, dev original (109 points), before -> after: err_med 6% -> 3%, coverage 97% -> 99%, above_high 2% -> 0%,
  width 72% -> 67% (groupby above_high 10% -> 0%, astype 6% -> 0%; merge p90 error 10% -> 19%: the sort-path term moved
  points that were 4-5% low to up to 22% high). Former val-v3 (81 points, in-sample): err_med 4% -> 3%, p90 25% -> 16%,
  coverage 91% -> 98%, above_high 7% -> 1%, width 72% -> 64%. Tier 1 analysis overhead: warm median 25 ms, p90 131 ms,
  max 200 ms (drop_duplicates; merge 196 ms), 0 of 219 over the 250 ms budget (the scatter statistic adds ~10 ms per key).

### Corrections to earlier statements (mine)
- The 297c09f rule "a memory-limit kill is an actual >= the cap" was wrong: the cap is on the child's *total* RSS. The
  incremental peak is >= `rss_at_kill - baseline` (baseline extrapolated from the same case's measured sizes). With
  the corrected rule the null_heavy 10M point is **inside** Tier 1's range (bound ~1.8-1.9 GiB vs high 2.07 GiB), so the
  "above-high, dangerous" reading of it in the val-v3 report (Tier 1 above_high 9%) is retracted; the corrected
  former-val-v3 figure, before the fixes, is 7%. Test and report text updated.
- The 4b note "+33 MB at n = 1M ... a fixed overhead I could not reproduce" was the table-residency term above, not an overhead.

### Run val-v4 (project owner; NOT run)
```
python -m benchmarks plan   --suite full --splits val-v4 --mem-limit-gb 2.5 --max-size 10000000
python -m benchmarks full   --splits val-v4 --tiers 0,1 --out benchmarks/results/val-v4 \
                            --mem-limit-gb 2.5 --max-size 10000000 --no-report
python -m benchmarks status benchmarks/results/val-v4          # counts only
python -m benchmarks evaluate benchmarks/results/val-v4 --val --reason "4b.2 held-out check of the repaired Tier 1"
```
`plan` reports 119 points, 105 under the static rule (14 skipped); the model-based planner will additionally skip the
points whose baseline + `high` exceeds 2.5 GiB (it predicts before measuring). Expected time **45-70 minutes**: ~95-105
points x ~13 s of measurement (about 20-25 min), ~4 s per point for the two prediction tiers (~7 min), and a one-time
generation of ~100 cached inputs (the 10M-row string frames dominate; 10-25 min). Close other programs (>= 6 GiB free)
and do not run tests meanwhile. The report is `benchmarks/results/val-v4/validation_report.md`. Read it once; if val-v4
shows failures, fix only what is structural and create `val-v5`.

### Next steps
1. val-v4 (above). The success criterion to hold the result to, stated now: Tier 1 above_high <= 3% per point on val-v4,
   every operation family covered, and no family that works on dev failing on val-v4.
2. Unexplained: drop_duplicates 8-13% under-prediction on 9-column frames at 0.5-1M rows (4a), the +-17% of the merge
   sort path between fan-out 2 and 6, read_csv over-prediction on nulls/dates (1.4x on val-v3).
3. Phase 6: calibrate the time models (inputs above); Tier 1 may then narrow time ranges.


## Phase 4b.3: val-v4 failed; astype bug, sanity guard, merge diagnosis, global range fallback

**Status: done on development data; NOT validated.** There is no held-out validation group in split version 5
and none was created or run in this phase; `test-v2` is sealed and unrun. Details and evidence:
`docs/benchmarks/val-v4-diagnosis.md`; tables in `docs/benchmarks/tier1-v3/`.

### val-v4 outcome (the one held-out check of the 4b.2 models)
Tier 1 RAM, 93 valid points: median error 4%, p90 28%, coverage 92%, **above_high 5.4% (5 points; criterion: <= 3%)**,
below_low 2%. The criterion FAILED. The five points: 3 x astype `float_to_str_nulls` (Tier 1 expected 0: a bug) and 2 x
merge `inner_overlap20_fanout10` (fold 0.79 / 0.83). The other families did not regress (groupby 2% / 17%,
sort / matmul / numpy.sort / read_csv as before). The OOM `high` rule had one false negative at 2048 MB (the
astype zero estimate). val-v4 is dev from split version 5 (access log, `provenance["val-v4"]`, results in
`benchmarks/results/dev-v5`). The 4b.2 claim "the repaired Tier 1 meets the criterion" is **not supported**.

- [x] 1. astype root cause: pandas 3 keeps a null as a null in `astype(str)`, so the sampled lengths were NaN, the
  estimate NaN, and `build` turned `max(0.0, nan)` into 0. Fixed (null share modelled: a null costs no string object;
  66.6 MiB measured = 69.8 B/row vs 69.4 modelled), `build` now refuses non-finite figures, regression tests,
  and a 40-cell audit of every Tier 1 path (`tests/test_tier1_audit.py`). Stored predictions of all 360 dev points:
  0 non-finite, 0 non-positive (before: 3). int / datetime / float all checked (int cannot hold nulls).
- [x] 2. Sanity guard (`nexus/guard.py`): reject a Tier 1 estimate (Tier 0 kept, reason in `Estimate.note`) if it failed,
  is NaN / infinite, has a non-positive expected RAM or time, or its expected RAM is more than 2x outside Tier 0's
  [low, high]. Counted on all 360 dev points before adopting the range condition: the strict "outside Tier 0's range"
  fired on 3 of 211 Tier 1 estimates, exactly the three zeros, and on 0 correct points; I nevertheless widened it to 2x
  because Tier 0 does not know about nulls (datetime with 4% nulls -> str: correct 69.5 B/row vs Tier 0 low 70.5; the
  strict rule rejects it, regression test). After the re-run the guard rejected 0 of 360 on dev.
- [x] 3. merge diagnosis (20 inner points, `merge_inner_table.md`): output-row estimates are right everywhere
  (0.96-1.03); under-prediction (fold 0.79-0.89) occurs in all 6 non-unique-right points with M / n_left <= 0.14 and in no
  other point; not low overlap, not fan-out, not output size alone. 4b.2 **partly patched a symptom**: the union-table
  term is real (pandas 3.1 `_factorize_keys` source: right keys first, then left keys into the same table), but its
  coefficients came from a grid whose own 0.83-1.17 scatter is this residual. **Mechanism of the residual not found**
  (probes pf1-pf4: peak 65 / 49 / 59 MiB for fan-out 2 / 6 / 10 at fixed n, reproducible; factorize alone flat; join step
  below the setup peak; table residency identical). Known limitation: up to ~20% low at Tier 1 expected for non-unique right
  keys with M / n_left <= ~0.15. No constant fitted.
- [x] 4. Range policy B (candidate C: `[Tier 1 low, Tier 1 expected, Tier 0 high]`) adopted globally
  (`nexus.ranges.UPPER_IS_TIER0_HIGH`). Pre-registered criterion on all 284 dev points: A (own range) above_high 1.1% (1.7%
  of 120 configurations), coverage 97.5%, width 0.64 -> admissible and still the criterion's winner; C 0.0% / 0.0%, 98.6%,
  width 1.78: adopted by decision (the only candidate with 0 points above high). val-v4 alone after the astype fix: A 2.2%
  (the 2 merge points), C 0.0%. Per operation C's width cost: astype x2.1, drop_duplicates x1.2, groupby x3.9, **merge
  x9.1 (above_high 8.1% -> 0%)**, read_csv x5.2, others x1.0; overall x2.9. Per-operation alternatives (C only for merge;
  a merge high from M / n_left; A everywhere with merge as a documented limitation) are **hypotheses needing a fresh
  split**. The stored dev predictions are the models' own ranges (A); C is applied in the pipeline and was scored from them.
- [x] 5. The one OOM false negative at 2048 MB (`high` rule): `v4/astype/float_to_str_nulls|n=10000000` (actual 665 MiB +
  input 1,689 MiB = 2,354 MiB; Tier 1 high = 0, Tier 0 high 839 MiB would have warned). The planner would NOT have
  caught it (baseline 939 MiB + Tier 1 high 0). After the fix: Tier 1 649 / 662 / 675 MiB, NEXUS warns, dev OOM table at
  2048 MB `high`: 0 false negatives, recall 100% at every limit 64-4096 MB (322 valid points), precision 75% at 2048.
  Planner caveat: its baseline uses the estimated, not the deep-measured, input size (object-heavy frames).
- [x] 6. Large-size gap: 8 of 283 valid RAM points exceed 1 GiB (drop_duplicates 2, read_csv 6; astype, groupby, merge,
  numpy.sort, matmul, concat, sort_values 0), maximum 1.51 GiB; 37 of 360 dev points were skipped by the cap (merge 20,
  drop_duplicates 7, astype 3, groupby 3, read_csv 2, matmul 1, sort_values 1). Everything multi-GiB is extrapolated.
  Commands for a >= 32 GB Linux machine (install, calibrate, plan, run, evaluate; NOT run):
  `docs/benchmarks/large-size-linux.md`.
- [x] 7. Dev re-run with the fixed code (`benchmarks/results/tier1-v3`, commit of the run recorded in the CSV), docs
  in `docs/benchmarks/tier1-v3/`. Before -> after on the val-v4 slice (Tier 1): coverage 92% -> 96%, above_high 5% -> 2%,
  p90 28% -> 24%. Split version 5 (val-v4 -> dev; `supersede_to_v5`, `maintenance migrate-val4`; the protected-group guards are tested with a
  temporary split that has a fake val case), `load_split` now resolves the path per call.

### Phase 6 inputs (not changed in 4b.3)
- **Time:** concat under-predicted (val-v4 bias 0.19x, 60% of points above `high`; val-v3 was 1.25x over, so the bias
  depends on the frame: category-heavy concat), groupby over-predicted (3.34x val-v4, 2.24x val-v3), astype over-predicted
  (1.41x, 2.20x), read_csv under-predicted (0.31x, 0.36x), float32 matmul over-predicted (2.84x). Shown to the user as buckets.
- **RAM:** concat of category-heavy frames is 23% low (`v4/concat/two_category_heavy` 10M: 595 MiB expected, 785 measured);
  merge sort path up to ~20% low when M / n_left <= 0.15 (unexplained); drop_duplicates 8-13% low on 9-column frames at
  0.5-1M rows (unexplained, 4a); read_csv over-predicts 1.2-1.4x on null / date columns.

### Next steps
1. A held-out split is needed before any claim; it must be created and frozen BEFORE it is run, and the 4b.3 changes
   (astype nulls, guard, policy C) are the frozen model state it would test.
2. Run the Linux large-size job (above) to replace the extrapolation above 4M rows.
3. Phase 6: time-model calibration; the merge residual; concat category-heavy RAM.


## Phase 4c: Tier 2, sandboxed sample dry runs with scaling extrapolation

**Status: implemented and evaluated on DEVELOPMENT data only (every number below is dev: dev + exposed-v1 + val-v3 +
val-v4; nothing is held out; no validation split was created or run; test-v2 sealed).** Tier 0 / Tier 1 models, the guard
and range policy C are untouched. Tier 2 is opt-in (`Pipeline(tier=2)`); the IPython session still runs Tier 0-1.
Evidence: `docs/benchmarks/tier2-dev/` (`README.md`, `config-a/`, `config-b/`, `probes/`).

### What was built (`src/nexus/`)
`dryrun_safety.py` (allowlist over the AST -> `Recipe`), `dryrun_sample.py` (nested samples), `dryrun_io.py` +
`_dryrun_child.py` (hand-over files, recipe executor, the sandbox child), `dryrun_fit.py` (scaling laws),
`dryrun.py` (orchestration, escalation, `tier2_estimate`), `Estimate.note` / `Estimate.diagnostics`, `Pipeline(tier=2)`.
Tests: 139 in `tests/test_dryrun_safety.py` (31 safe + 72 unsafe / adversarial snippets: aliasing, chains, lambdas, walrus,
imports, `eval`, shadowed `pd` / `str`, subclasses, in-place calls, URLs, magics) and `tests/test_dryrun.py` (fits,
nested / coordinated sampling invariants, sandbox timeout / memory cap / crash, end-to-end sort, escalation, and a
**spawned daemon process that starts the sandbox**, the Windows constraint). Full suite and lint green.

### Design decisions, with the alternatives
| # | decision | alternatives considered | why |
|---|---|---|---|
| 1 | sandbox = a fresh interpreter via `subprocess` (`python -m nexus._dryrun_child`), hard wall-clock timeout and RSS cap enforced by the parent killing it | `multiprocessing` spawn; threads | `multiprocessing` children cannot start children from a daemon process (the benchmark's prediction worker is one) and under Windows `spawn` re-imports the kernel's `__main__`; threads share the address space with the user's objects |
| 2 | samples handed over as raw `.npy` files in a private temp dir (strings pickled), loaded into ordinary memory by the child | memory-mapped files; shared memory | a memory map is counted as resident when touched, which would put the input into the measured peak; shared memory cannot hold Python strings and behaves differently on Windows / POSIX; file cost is small next to a few-MiB sample |
| 3 | the child executes a `Recipe` (data), never the source text | `exec` / `eval` of the cell in the child | nothing the user wrote is evaluated anywhere; unknown means unsafe |
| 4 | sampling per operation (table in `dryrun_sample.py`): key-hash for merge (both frames, same predicate), groupby and drop_duplicates (equal rows hash alike); row samples (order kept) for astype / sort_values / concat / np.sort; leading rows of a and columns of b (scale x, work ~ x^2) for matmul; lines from 8 byte offsets for read_csv | plain row samples everywhere | a row sample thins both merge sides independently (matches vanish, the output ~ x^2 instead of x) and removes duplicates (tested: a row sample sees >95% unique where the real frame has 71%) |
| 5 | **sample sizes: A = 4% of the rows (40k..250k) declared first; B = 10% (40k..1M) evaluated as the alternative; default = B**, 4 nested sizes (1/8, 1/4, 1/2, 1 of the largest) | 1% / 2% / 4% with a 250k cap | A left 142 of 322 RAM fits below the measurement floors; B: 137 -> 236 RAM fits (time 145 -> 173) at a similar overhead (median 2.2 s vs 2.0 s). **This choice was made after seeing dev results (a configuration-level choice, not per point) and is not validated.** The default can be switched back with `NEXUS_DRYRUN_FRACTION` / `NEXUS_DRYRUN_ROW_CAP` |
| 6 | three laws with an intercept, `y = a + b f(n)`, `a, b >= 0`; FORWARD cross-validation (fit smaller samples, predict the next); candidate laws within max(2x best, best + 0.05) all enter the range; range = exp(-1.28 sigma) .. exp(+1.64 sigma) with sigma = CV x log2(target / largest sample) | leave-one-out; AIC | extrapolation is the task; a wrong exponent costs a constant factor per doubling so the spread must grow with the distance |
| 7 | refuse (no estimate) when < 3 sizes clear the floors, the value does not grow (x1.3), or the best forward-CV error > 25% | answer anyway | an unreliable fit is worse than Tier 1 |
| 8 | floors 1 MiB RAM / 2 ms time (allocator chunking, timer and first-call jitter; probe: first call of a 50k-row sort 1.8-9.4 ms vs 1.5 ms warm) | 4 MiB / 10 ms (first draft: it rejected every sample of a 1.5M-row merge in the pilot, before any dev evaluation) | the CV gate, not the floor, carries reliability |
| 9 | text keys above 6M rows are not hashed ("no sample"), 15 dev points | hash any size (~1.5 s per 10M strings) | overhead budget; listed as a failure, not tuned |
| 10 | escalate to Tier 2 only if RAM `high` > 50% of the available RAM, or the range is wide (>= 100% of expected) AND the expected run time >= 5 s | always | a dry run costs ~2.2 s whatever the cell does; on dev it was cheaper than the real run for 13% of the points |
| 11 | **no combination of Tier 1 and Tier 2 is adopted**; `hull` (Tier 2 expected, union of ranges) and `geomean` are reported | a per-operation switch | a per-operation choice made on dev needs a fresh split |

### Evaluation (dev; configuration B; `docs/benchmarks/tier2-dev/config-b/tier2_vs_tier1.md`)
Qualifying cells: 259 of 322 points with Tier 1 predictions got a dry run that fitted something (RAM 236, time 173);
the rest: no fit above the floors (53 RAM), unreliable CV (12), no growth (6), unsafe / not sampled (the text-key limit
above, 15). Medians of |expected / actual - 1| on the points where the Tier 2 fit was accepted (`err_med`; coverage in brackets):

| op | RAM Tier 1 | RAM Tier 2 | time Tier 1 | time Tier 2 |
|---|---|---|---|---|
| astype | 1% (100%) | 15% (60%) | 67% (97%) | **21%** (78%) |
| drop_duplicates | 11% (100%) | 13% (89%) | 28% (97%) | 32% (79%), bias 0.70 |
| groupby | 1% (100%) | 14% (76%) | 95% (79%) | **33%** (50%), bias 0.67, above_high 43% |
| merge | 8% (97%) | 13% (79%) | 38% (100%) | **16%** (90%) |
| read_csv | 22% (100%) | **15%** (74%) | 66% (100%) | **4%** (100%) |
| sort_values | 1% (100%) | 3% (96%) | 38% (95%) | 31% (85%), above_high 15% |
| concat | 8% (100%) | 9% (100%) | 44% (100%) | 32% (80%) (5 fits) |
| matmul | 3% (100%) | 45% (44%), bias 0.55 | 6% (100%) | 50% (50%), bias 0.62 |
| numpy.sort | 0% (100%) | 0% (100%) | 21% | 25% (3 fits) |
| ALL | 3% (100%) | 13% (78%) | 53% (96%) | **25%** (80%), above_high 11% |

* **Time** is where Tier 2 helps: the first-draft time models are off by 0.3x-3x, a measured sample is not. read_csv
  (Tier 1 under-predicted 0.36x) is fixed (median error 66% -> 4%, bias 1.02), astype / groupby / merge roughly halve.
  The cost: Tier 2's own time ranges are very wide (median width 16x of expected overall, up to 78x for merge) and
  under-cover for groupby, sort_values, drop_duplicates and matmul; the `hull` keeps 99% coverage at width ~20x.
* **RAM**: Tier 2 never beats Tier 1's median on the operations Tier 1 models structurally (astype, groupby, merge,
  sort, concat, matmul); it is comparable only for read_csv and drop_duplicates, and its ranges cover 78% vs 100%.
  `geomean` of both improves over Tier 2 alone but not over Tier 1 (10% vs 3%).
* **Merge residual (target 1)**: of the 8 non-unique-right / small-output points (incl. both failing configurations)
  Tier 2 fitted RAM for 6 and was within 3-24% on 4 (v3 overlap25_fanout6 1M x1.03 / 3M x1.24; v4 overlap35_fanout7 1M x1.04 /
  3M x1.05, where Tier 1 was x0.86-0.89 and x1.85), but x11.2 on `overlap20_fanout10` 1M (outside its own range) and x1.86 on
  `inner_overlap10` 3M; no fit for `overlap20_fanout10` 3M. So Tier 2 **can** see what Tier 1 misses, **unreliably**: a
  sampled merge shows the real sort-based path, but one 1M-row sample table is not the 3M-row one. Under config A it fitted 1 of 8.
* **Overhead**: median 2.2 s (max 13.7 s, concat; the hashing of text keys and the writing of samples), 3.8x the median real
  run time; the dry run was cheaper than the real run for **13%** of the points (merge 0%, drop_duplicates 24%, groupby 29%).
  By input size the median overhead is 1.9 / 2.3 / 2.5 s at 1M / 3M / 10M rows against median run times of 0.18 / 0.51 / 0.89 s:
  **on dev it never pays for time at these sizes**; break-even needs a cell that runs longer than ~5 s (`MIN_RUN_S`), i.e.
  larger inputs than the 2.5 GiB machine can hold (`docs/benchmarks/large-size-linux.md`), or a RAM-risk case.
* **Where Tier 2 is NOT worth it / fails**: (a) RAM of hash-table operations with few distinct keys: samples show a fully
  resident table of ~75-87 B/row that falls as the real table saturates at 2^20 entries; probe (3M rows, 12,000 distinct
  strings, config A sizes) extrapolated **277 MiB for random keys vs a real 109 MiB (x2.55)**, and for sequential keys (real 71 MiB) the fit
  was refused (CV 0.26): the presize cap and the key layout (4b.2) cannot be represented by the three laws, and key-hash sampling
  thins dense keys; Tier 1 models exactly this; (b) matmul (BLAS thread scaling: time bias 0.62, above_high 50%) and
  numpy.sort / cheap row-wise ops (too cheap to clear floors); (c) cells under ~5 s; (d) cells that are not a single
  supported operation: **63 of 322** dev points got no usable Tier 2 estimate (unsafe or unsampled cells, 15 of them the text-key limit; the rest unreliable fits); real notebook cells are mostly chains; (e) text keys > 6M rows.
* **Fixed costs and cold start**: the intercept absorbs them; the first call of a tiny sample can be 1.8-9.4 ms vs 1.5 ms
  warm (probe), which is why 2 ms is the time floor.

### Hypotheses (need a fresh split; not adopted)
(1) use Tier 2 time only for read_csv, astype, merge, groupby (median error halves or better) and keep Tier 1 for the rest;
(2) use Tier 2 RAM only for read_csv; (3) gate Tier 2 on its CV error (fits with CV < ~0.1); (4) a Tier 2 that fits only the
non-hash part and takes the table from Tier 1; (5) a presize-aware extrapolation (fit the sample sizes above 2^20 only,
needs larger samples).

### Next steps
1. A held-out split must be frozen before anything about Tier 2 is claimed.
2. Run the Linux large-size job and rerun `tier2_eval` there: the regime where a ~2 s dry run is cheap compared with the cell.
3. Phase 5 (risk and suggestions) can consume Tier 1 now; Tier 2 time for read_csv / merge / groupby is the useful part.


## Phase 4d: the adaptive controller, val-v5, and the ablation

**Status: controller implemented exactly as pre-registered; evaluated on DEVELOPMENT data only (replay); NOT validated.**
`val-v5` is frozen and was NOT run. Tier 0, Tier 1, the guard, policy B and the Tier 2 estimator are untouched;
`test-v2` is sealed. Pre-registration (committed before any Phase 4d number): `docs/benchmarks/phase4d-preregistration.md`.

- [x] 0. Pre-registration (rules R0-R4, success criteria S1-S5, failure statement, minimum evidence), commit `2611658`.
  The groupby multiplier 1.5 = 1 / 0.667, the Tier 2 groupby time bias already reported in Phase 4c.
- [x] 1. `nexus/controller.py`: R1 Tier 2 RAM only raises `high` to its expected value; R2 time from Tier 2 for read_csv /
  astype / merge, groupby with `high` x1.5, everything else Tier 1 (bucket); R3 escalation only on (a) RAM high > 50% of free
  RAM, (b) Tier 1 time >= 5 s, (c) Tier 1 fell back on its time budget with a wide Tier 0 range, AND safe AND the dry-run
  memory budget (need = 200 MiB + f x (inputs + RAM high), budget = 25% of free RAM, child cap = min(budget, 8 GiB)); fail
  closed with a recorded reason; 60 s total budget; every Estimate carries tier + reason in `note` and the decision in
  `diagnostics["controller"]`. `Pipeline(tier=2)` uses it (the Phase 4c always-escalate path stays for the evaluation).
  35 mocked-model tests: each trigger, no-trigger, unsafe cells, free RAM low / unknown, budget exhaustion, child timeout /
  died / memory_limit through the real dry run, an exception in the dry run, a property test that no RAM bound is ever
  lowered, and a **stress test with 10 MiB of free RAM: no child process is started, the estimate is Tier 1 with "fail closed",
  the frame is unchanged**.
- [x] 2. Multi-statement coverage (`docs/benchmarks/phase4d-dev/multistatement.md`, 51 realistic cells, analyzer NOT loosened):
  **6 of 51 accepted (12%)**: the 5 single-operation controls and a `%time`-prefixed cell. Rejected: 17 more than one statement,
  15 method chain / computed receiver, 7 non-literal argument (a variable such as `keys`), 3 other statements (import, def,
  loop, with), 1 column assignment, 1 in-place call, 1 operation outside the allowlist. 0 of 8 variable-argument, 0 of 7
  intermediate-assignment, 0 of 9 chain, 0 of 6 filter, 0 of 5 pipeline cells pass. Seven relaxation PROPOSALS (resolve literal
  names, per-statement dry runs, whitelisted chains, pure wrappers, literal filters, literal agg dicts, whitelisted imports) with
  their risks are listed; none implemented. **Most real notebook cells never reach Tier 2.**
- [x] 3. `val-v5` (split version 6, digest-frozen, leak-protected like val-v3 / val-v4): 47 configurations (merge 9 incl. 5
  non-unique-right small-output shapes, drop_duplicates 7 null-heavy, astype 9 incl. card 9k / 45k / 200k and nulls, groupby 8,
  sort 3, concat 3 incl. category-heavy, read_csv 3, matmul 2, np.sort 3), seeds >= 501, no knob value / seed / array shape shared
  with any dev split or test-v2 (tests pin it); row sizes 3M / 10M / 30M, np.sort 100M-400M, matmul 8000-16000: 141 points, 27 with
  > 2 GiB of inputs, 140 runnable under a 24 GiB cap. Group constants refactored (val-v3 / val-v4 are provenance labels). The runner
  now records kernel, distribution, CPU model, swap, and the machine calibration (`meta.json`), and `--require-calibrated` refuses to
  run without it; paths are `pathlib` throughout. `evaluate --val` appends the controller section with S1-S5 verdicts
  (MET / FAILED / INCONCLUSIVE).
- [x] 4. Controller replay on dev (`docs/benchmarks/phase4d-dev/controller_vs_tier1.md`, 322 points; **all dev**). Tier 1 alone
  vs controller, ALL operations:

  | free RAM | Tier 2 attempted | Tier 2 used | fail-closed | unsafe | RAM above_high | RAM err_med | time err_med | time within one | overhead med (s) / of real run |
  |---|---|---|---|---|---|---|---|---|---|
  | 2.5 GiB (dev cap) | 14% | 8% (25) | 2% (6) | 2% (5) | 0% -> 0% | 3% -> 3% | 53% -> 44% | 100% -> 100% | 2.7 s / 4.1x |
  | 8 GiB | 4% | 2% (6) | 0 | 1 | 0% -> 0% | 3% -> 3% | 53% -> 52% | 100% -> 100% | 2.3 s / 1.1x |
  | 32 GiB | 2% | 0 | 0 | 1 | 0% -> 0% | identical | identical | 100% -> 100% | 6.1 s / 0.6x (8 cells, trigger (b) on ops without a Tier 2 time rule) |

  Per operation at 2.5 GiB: merge time err 38% -> 20% (46% of points use Tier 2), read_csv 68% -> 44% (33% use it; at 8 GiB 25%),
  everything else unchanged; RAM unchanged in every scenario (above_high 0%, width 178% both). Triggers at 2.5 GiB: (a) 47, (a)+(b) 4, (b) 4. **What this says:** on
  dev, whose cells run 0.2-0.9 s, trigger (b) almost never fires, trigger (a) fires only because the free-RAM scenario is
  small (policy B's `high` is Tier 0's wide high), so the controller is mostly "Tier 1 kept" and its measurable gain is the time
  of merge / read_csv under a small RAM. It never made RAM worse (no bound lowered, above_high 0% both). The dry run cost 2-6 s
  and exceeded the real run time at the median (4.1x at 2.5 GiB): where it fires only because of RAM risk the overhead is not the
  point; where it fires for time (b) on a long cell it is 0.6x. **WHAT-IF (not pre-registered), always escalate when safe, 32 GiB:**
  Tier 2 used on 112 of 322, time err_med 53% -> 28%, time coverage 92% -> 88%, RAM above_high 0% but width 178% -> 189%, overhead 2.0 s / 8.5x of the
  real run: Tier 2 time is better but not cheap on short cells.
- [x] 5. VM runbook written (`docs/benchmarks/val-v5-linux-runbook.md`): install, `nexus-calibrate-machine --force` first
  (recorded), plan (`--mem-limit-gb 24 --max-size 400000000`), full run with `--tiers 0,1,2 --require-calibrated`, `evaluate --val`.
  Expected 20-30 h wall-clock, tens of dollars (estimates, not measurements). **Not run.**

### Design decisions and alternatives
| decision | alternative | why |
|---|---|---|
| the controller is a pure function of (Tier 0, Tier 1, free RAM, stored dry run), replayed from stored dry runs | re-run the dry runs live on dev | the dry runs already exist (360 points); a live rerun would cost ~35 min and add noise without testing the rules |
| (c) = Tier 1 fell back on its time budget AND a wide Tier 0 range | "the cell is expected to exceed the analysis budget" read as an input-size test | the pre-registered reading needs no new statistic; it never fired on dev (the 250 ms budget was never exhausted) |
| RAM cross-check raises `high` to Tier 2's EXPECTED value | raise to Tier 2's `high` | Tier 2's `high` is 2-5x wider than its expected (ranges up to 450%) and would raise on every point |
| free-RAM scenarios (2.5 / 8 / 32 GiB) declared up front | the dev machine's actual free RAM per point | the dev machine's free RAM at run time (~2 GiB) would put every point under the (a) trigger |
| for val-v5 the replay uses each point's recorded free RAM at its start | a fixed scenario | the controller would have seen exactly that value |

### Next steps
1. Run val-v5 on the Linux VM (runbook); read the report once; S1-S5 as pre-registered decide. Fewer than 20 escalated points makes
   S3 inconclusive; many 10M+ text-key cells are "no sample" (text keys above 6M rows are not hashed), which limits it.
2. If the controller is validated: relaxations P1 / P2 (resolve literal names, per-statement dry runs) are the only route to
   Tier 2 on real notebook cells (12% accepted today), each needs its own safety review and a fresh split.
3. Phase 5 (risk and suggestions) can consume Tier 1 / policy B and the controller's recorded tier and reason.


## Phase 4e: de-risk val-v5 and measure real-cell coverage

**Status: done; val-v5 NOT run; models, controller and the val-v5 split content untouched; test-v2 sealed.**

- [x] 1. **Pre-registration Amendment 1** (dated 2026-11-18, commit `3134216`, appended to
  `docs/benchmarks/phase4d-preregistration.md`; the original text is unchanged; written before val-v5 ran).
  (a) The original S4 ("no harm") covered RAM only (controller above_high <= Tier 1's, no bound lowered) and said nothing
  numeric about time or width: S4 is now five numeric checks: RAM above_high count <= Tier 1's; no RAM bound lowered; RAM
  width <= 1.25x Tier 1's; time within-one >= Tier 1's minus 1 pp; share of points above `time_high` <= Tier 1's plus 2 pp
  (thresholds fixed by principle, not from dev). (b) Run priority: P1 merge, groupby, astype, drop_duplicates, read_csv;
  P2 concat, sort_values; P3 np.sort, matmul (skippable); S1-S5 are evaluated on the groups that COMPLETED and the report
  lists which did (a group is complete when every point has a final status). (c) Partial runs: verdicts only for completed
  groups (union and per group), incomplete groups excluded and listed as counts, minimum evidence on the union, "val-v5 NOT
  EVALUATED" if P1 is incomplete. Implemented in `benchmarks/controller_eval.py` (`criteria`, `completion`,
  `validation_section`, used by `evaluate --val`) and in the suite (val-v5 points are ordered by priority, cases and sizes kept).
- [x] 2. **Linux smoke test: NOT possible here.** WSL2 has only the stopped `docker-desktop` helper distribution; the Docker
  client exists but the daemon is not running; I did not start Docker Desktop or pull images. Instead the Linux / POSIX
  branches were tested with fakes (`tests/test_linux_branches.py`, 11 tests: VmRSS / VmHWM, ru_maxrss fallback, clear_refs
  reset and its failure, faults, /etc/os-release, /proc/cpuinfo, no `CREATE_NO_WINDOW`, no fork); no portability bug found.
  Exact Docker / WSL2 commands (incl. a 2 GiB cgroup run of the instrument validation): `docs/benchmarks/phase4e/linux-smoke.md`.
  **Found and fixed:** a runner killed mid-write left a torn CSV row that crashed or corrupted the next resume
  (`ResultStore` now drops torn rows; harness bug, not a model change).
- [x] 3. **Pilot and resume.** `python -m benchmarks full ... --pilot N` runs the first N points (priority order, whole cases
  so the largest sizes are timed), writes `pilot.json` (seconds per point, mean, extrapolated hours for the rest: mean of
  same-size pilot points, scaled linearly in rows / quadratically in the matmul dimension for sizes not reached, low / high
  from the fastest / slowest point) and logs a summary; pilot points are real results and are not repeated by the full run.
  Tests (10, `tests/test_pilot_resume.py`): priority order, extrapolation, `--pilot` end to end, torn rows (incl. a quoted
  newline), and **a real runner process killed mid-run then resumed**: the finished point's row is byte-identical, no
  duplicates, every row has the header's width, missing predictions filled in. Runbook updated (pilot + interrupted runs).
- [x] 4. **Real-cell coverage study** (`benchmarks/realworld/coverage.py`; static: JSON + `ast.parse` + the unchanged
  analyzers over stand-in operands; never executes cell code, no downloads; 7 tests incl. a notebook full of side-effecting
  cells that must not run). Per cell: supported operation detected (Tier 0/1 model exists), Tier 2 safety verdict and reason;
  aggregates by operation and by reason; a counting-only ranking of the relaxation proposals P1-P7 (+ P8: bare imported names
  such as `read_csv(...)`). On the 51 handwritten cells it reproduces the Phase 4d verdicts exactly (6 of 51 accepted): a supported
  operation is detected in 49 (96%), Tier 2 accepts 12%; ranking: P2 per-statement 15 (35% of the rejected supported-operation
  cells), P3 chains 8 (19%), P5 filters 4 (9%), P1 literal names 3 (7%), P4 wrappers 2, P6 agg dict 2 (`docs/benchmarks/phase4e/
  coverage_handwritten51.md`). **These are handwritten cells, not real notebooks: no real notebook has been analysed yet.**
  Command: `python -m benchmarks.realworld.coverage <folder of .ipynb> --out docs/benchmarks/phase4e/real`.

### Next steps
1. Give me the notebook folder and run the coverage command; decide on relaxations (still proposals, each needing a safety
   review and a fresh split) only from real counts.
2. Run the Linux commands (or Docker) before the VM; then the one-hour pilot (`--pilot 12`), then the full val-v5 run.

## Phase 5: risk engine and rule-based suggestions

**Status: done on dev; held-out suggestion run NOT executed; Tier 0/1/2, guard, range policy B and controller untouched;
test-v2 and val-v5 sealed and unrun. Nothing was tuned on held-out data.** Pre-registration: `docs/benchmarks/phase5-preregistration.md`
(committed `aa95a21` before any Phase 5 number existed; Amendment 1 written after reading dev run 1).

- [x] 0. Pre-registration (risk classes, margin 0.85, confidence floor 0.30, HIGH_RISK on `expected > headroom`, UNKNOWN never OK,
  time as bucket only, R1-R4, B2 thresholds 20% / 64 MiB, S1-S5, held-out design).
- [x] 1. `nexus/risk.py` (`classify`, `assess`, `RiskReport`); `ResourceSnapshot` gained optional `swap_free` / `rss`. 20 tests:
  zero free RAM, huge swap, cgroup below host RAM, low confidence, guard fallback, no estimate, partly covered cell, non-finite.
  Session prints WARN / HIGH_RISK by default, everything in verbose.
- [x] 2. `nexus/suggestions/` (7 rules, conservative liveness, textual patches that keep comments, magics refused). Refusal battery
  30 cells (all refused), acceptance battery 15 (all accepted with the right label), preserving results verified equal.
- [x] 3. Re-estimation on a virtual state with the frozen models; filters and ranking as pre-registered; hidden candidates kept
  only for evaluation (`keep_hidden`).
- [x] 4. `%nexus status | explain | suggestions | apply <n>` (apply prints, never runs or edits).
- [x] 5. Suggestion benchmark `benchmarks/suggestions/` (split v3: 40 configurations, 21 dev / 19 held-out, sha256 per family,
  digest-checked; held-out access gated and logged to `docs/benchmarks/phase5-heldout-access-log.md`).
- [x] 6. Risk evaluation on dev, stored data only (`python -m benchmarks.risk_eval benchmarks/results/tier1-v3 --out docs/benchmarks/phase5-risk-dev`).

### Risk engine on dev (stored Tier 1 predictions, simulated limits 64 MB - 4 GiB; dev, not validation)
**ERRATUM (2026-11-21, Phase 6b): the numbers in this paragraph were computed on policy-A Tier 1 ranges, not policy B.** On
policy B (`docs/benchmarks/phase5-risk-policyB/`): R1 100% MET, R2 pooled 25.0% but per operation merge 58.8% and read_csv 78.0% > 50%:
**R2 FAILED per operation (merge, read_csv)**; R3 98.6% MET; R4 0 UNKNOWN. **The risk engine therefore does not meet all of its
pre-registered criteria.** Candidate risk-v2 fixes are hypotheses for a fresh split after the held-out runs (dated note in
`docs/benchmarks/phase5-risk-policyB/README.md`). The paragraph below is kept as it was written.
R1 recall 100% (1119/1119, Wilson lower 99.7%) PASS; R2 pooled false alarms 14.0% (per limit 56% at 64 MB, 46%, 41%, 12%, 10%, 5%
at 2048 MB; per op 0-44%, read_csv highest, no op above the 50% bar) PASS; R3 HIGH_RISK precision 98.6% PASS; R4 0 UNKNOWN, 0
missed crashes. Caveats: at 4096 MB there are 0 positives (no claim); numpy.sort has 16 positives; the false-alarm rate is high at
the smallest limits where few points are negative; this is dev data and the single baseline of the existing OOM table.

### Suggestions on dev (`docs/benchmarks/phase5-suggestions-dev/`)
Run 1: S2, S3, S4 FAILED (one `downcast_numeric` on merge: predicted -27% RAM, measured +47%). Fixed by refusing merge for that
rule (Amendment 1). Run 2 (same dev configurations): S1 PASS (0 preserving bugs), S2 PASS (0 of 15 harmful, 0 increases), S3 PASS
(n=11, median |error| 10.0 pp, p90 33.2 pp, bias +7.2 pp), S4 PASS (12 of 15 = 80.0%, exactly at the bar). **These passes follow a fix
made after reading run 1 on the same data.** Honest limits: only 19 of 40 dev cells were risky (pre-registered >= 30 NOT met); 15 shown
suggestions; rule-level claims for avoid_copy (4), downcast (3) and read_csv (6) only; `select_columns` and `key_dtype` have 1 shown
each and their predictions are optimistic (46% predicted vs 13-17% measured), the frozen Tier 0 model overstates column savings.
`text_to_category` produced no risky cell; `delete_unreferenced` produced no suggestion (not measured for peak). Hidden candidates
(filtered out) were not measured beyond those listed.

### Held-out suggestion run (executed afterwards; outcome in "Phase 5b" below)
*Written before the run, kept as it was:* it had not been executed when Phase 5 was committed.
```
python -m benchmarks.suggestions run --heldout --reason "Phase 5 held-out check of the rule-based suggestions (S1-S4)"
python -m benchmarks.suggestions evaluate --heldout --reason "Phase 5 held-out check of the rule-based suggestions (S1-S4)" --out docs/benchmarks/phase5-suggestions-heldout
```
Run it once on the frozen state; afterwards the 19 configurations are dev data. Needs ~3 GB free RAM; ~30 min.

### Next steps
Phase 6 (calibration); a risk validation split on a large Linux machine with positives at 4 GiB+; improve the column-saving prediction
(needs a model change, out of scope here); more risky suggestion cells.

## Phase 5b: consequences of the held-out suggestion check

**Status: the held-out suggestion run was executed once on the frozen Phase 5 state and read (2026-11-18; access log:
`docs/benchmarks/phase5-heldout-access-log.md`). Verdict: S1 and S2 PASSED, S3 and S4 FAILED. The 19 held-out configurations are now dev
data. Tier 0/1/2, guard, range policy B, controller, risk engine thresholds, the 20% / 64 MiB filter thresholds, `test-v2` and `val-v5` are
untouched; the held-out benchmark was NOT re-run and nothing was retuned.** Report: `docs/benchmarks/phase5-suggestions-heldout/suggestions_heldout.md`.

### Held-out outcome, as it came out (pre-registered S1-S4, Part B4)
| criterion | result | verdict |
|---|---|---|
| S1 no `preserving` bug | 0 cases | PASS |
| S2 do no harm (>10% more RAM) | 0 of 12 shown; 0 measured increases among all candidates | PASS |
| S3 predicted vs measured saving (target median <= 15 pp, p90 <= 35 pp) | n=9, signed bias 2.2%, median 5.5, p90 39.0 | **FAIL** (p90) |
| S4 shown with measured saving >= 20% and >= 64 MiB (target >= 80%) | 9 of 12 = 75.0% | **FAIL** |

12 candidates were measured and all 12 were shown (36 cells run, 15 risky). S3 has n=9 because the three `avoid_copy` suggestions have no
predicted saving (see item 3) and are not in it.

### Attribution by rule (per-suggestion table of the report)
Every S3 and S4 failure belongs to one rule, `select_columns`, which produced the three suggestions of the configurations
`downcast_numeric/M1/num8`, `key_dtype/M1/k_wide` (both filed under other rule families by configuration, produced by the
`select_columns` rule) and `select_columns/M2/w6`:

| suggestion (rule `select_columns`) | predicted | measured | error (pp) |
|---|---|---|---|
| downcast_numeric/M1/num8@7.9M | 56.2% | 18.6% | 37.6 |
| key_dtype/M1/k_wide@7.1M | 58.8% | 14.6% | 44.2 |
| select_columns/M2/w6@11.2M | 45.8% | 12.6% | 33.2 |

The other six (all `read_csv_options`) predicted 90.0-91.0% and measured 90.2-96.6% (errors 0.2-5.6 pp). The three `avoid_copy`
suggestions measured 71-83% and have no prediction. All three `select_columns` suggestions measured below the 20% bar, so they are exactly
the three S4 failures. Dev showed the same pattern (predicted 46%, measured 13%; run 2 of Phase 5 above), so the held-out result confirms
a bias that was already visible, it is not a new surprise.

**Post-hoc subset, not a pass.** Without the three `select_columns` suggestions, S3 over the remaining six points (median ~3 pp, p90
~5.6 pp) and S4 (9 of 9 = 100%) would meet the numbers. That subset was chosen after reading the result, so it does **not** count as passing
S3 or S4. The Phase 5 suggestion layer FAILED its pre-registered held-out check; what changes below is the consequence, not a re-score.

### 2. `select_columns` disabled by default (post-hoc decision)
Decision taken after the held-out failure, not pre-registered: `SelectColumnsRule.enabled_by_default = False`. Evidence: dev predicted 46%
vs measured 13%; held-out predicted 46-59% vs measured 13-19% on three suggestions. Enable it explicitly with `NEXUS_ENABLE_RULES=select_columns`,
`%nexus rule enable select_columns` (per session, `%nexus rule disable ...` to undo) or `suggest(..., enable={"select_columns"})`;
when on, its saving figure is an over-estimate (documented in the rule's docstring). The suggestion benchmark worker opts in explicitly so the
stored measurements stay reproducible. Test: `test_select_columns_is_off_by_default_and_opt_in_works`. The rule's safety logic (S1, S5) is unchanged
and passed.

### 3. `avoid_copy`: why no predicted saving, and what the interface says now
`avoid_copy` has no frozen operation model (a copy is not an estimated operation), so its candidate carries `descriptor_saving` (the size of the
avoided copy) and `engine._finish` returns early on that path: it applies only the 64 MiB floor and leaves `saving_frac = 0.0`, never calling
`meaningful()`. So the pre-registered 20%-of-peak condition (B2) was **not applied** to `avoid_copy` or `delete_unreferenced` suggestions: no
before-estimate of the cell's peak exists to take a fraction of. They passed on bytes alone, and the held-out report shows "predicted n/a".
(Amendment 1 said "thresholds still apply"; that was only true for the bytes threshold, which is a gap between the text and the code.) The
measured savings (71-83%) were far above the bar, so no harm resulted here, but the filter was weaker than stated.
Fix without changing a threshold: the interface (`nexus/suggestions/format.py`) now says "no estimate of saving" for every suggestion whose saving is
not a model re-estimate, and names what the number is (the size of the avoided copy; freed headroom for delete). Recorded as Amendment 2 in the
pre-registration. Nothing was re-run.

### 4. `%nexus suggestions` and `%nexus explain`
Both now print, for every suggestion, a line `what changes:` with the plain-words meaning of its label (`SEMANTICS_WORDS` in `suggestions/base.py`),
the existing detail, and either the re-estimated peak with the predicted saving or "no estimate of saving". `%nexus explain` appends the
suggestions of the last cell. Note on the wording: the repository had no pre-defined text for `changes_results`; the wording used is
"the result is not the same as before: later cells that use it, or use what it removes, may fail or give different answers" (tested).
If a different exact wording is required it is one dict entry.

### 5. Probe, not a fix: where is the peak of a merge made? (`docs/benchmarks/probes/`)
`merge_peak_probe.py`, results `merge_peak_probe_results.md` / `.json`. **Hypothesis tested:** the frozen model's column-bytes-proportional saving
overstates because the merge peak has a large width-independent part (join indexers, key factorisation / hash table, selection copies); dropping
columns only removes the width-dependent part. Refuted if the measured saving tracks the dropped share of the bytes.
Setup: template M1 mirrored (left = k, v + payload; right = k, w, x0, x1; every left row matches one right row), 4 column mixes (float6, float2,
int6, mixed with 2 string columns), 0.5/1/2M left rows, right of 1,000 or 500,000 rows, three variants (full, selected inside the measured region,
narrowed in setup), OS peak (median of 3, `nexus.measure`) plus tracemalloc stage peaks and live allocation sites. Only pandas 3.1.1 /
numpy 2.5.5 on the Windows development machine.

Findings (probe, not validated claims):
- The peak did **not** follow the dropped bytes: with 50-90% of the input bytes dropped the OS peak was the same within 0-1% in 20 of 24
  configurations (e.g. 2M rows, 500k right: 80 MiB in all three variants for all four mixes); in the other three (2M rows, right 1,000) the
  selection saved 9% (62 -> 56 MiB) and in the mixed 2M/1,000 case the two measurements were censored.
- tracemalloc places the peak in `pandas.core.reshape.merge._factorize_keys` (hash-table construction and lookup arrays, about 32 + 15 + 15 MiB at
  2M rows, ~40-44 B per left row), identical for all three variants. The result's payload is not what sets the peak here.
- So the hypothesis is **supported** in this regime: the peak is a function of rows, not of the width of the carried columns. The measured
  13-19% saving in the benchmark is not reproduced either (0-9% here).
Limits: probe peaks are 20-88 MiB, below the benchmark's 200+ MiB regime and near the instrument's 64 MiB floor, so differences of a few MiB
are not resolved; only N:1 joins with a unique right key; no duplicate-key (many-to-many) merges, where the result can dominate and the saving
may be real; groupby (the other half of the rule) was not probed; one pandas version.

### 6. Phase 6 inputs (added; the 4b.3 list above stays)
1. **`select_columns` saving model:** the frozen Tier 0 merge / groupby column-saving is too optimistic (46-59% predicted vs 13-19% measured, dev
   and held-out); the probe says the merge peak is row-driven (`_factorize_keys`, ~40-44 B/row) and independent of payload width for N:1 joins.
   Needs a model with a width-independent term and a check on many-to-many joins and on groupby, at >= 200 MiB, before the rule is enabled again.
2. **concat time** (under-predicted, val-v4 0.19x), **groupby / astype time** (over-predicted 3.34x / 1.41x on val-v4): see 4b.3 list.
3. **Category-heavy concat RAM** (23% low, `v4/concat/two_category_heavy`).
4. **`avoid_copy` savings:** no model; measured 71-83% of the peak while the copy's own size is the only number available. Needs an estimate
   of the unmodified cell's peak so the 20% condition can be applied, then a re-check on a fresh split.
5. Make the pre-registered filter apply to descriptor-sized savings (needs item 4) and re-check on a fresh held-out set; the Phase 5 held-out
   set is now dev, so a new suggestion split must be created and frozen before any new claim.

### Next steps
Phase 6 (calibration) with the inputs above; a new frozen suggestion split for any further S1-S4 claim.


## Phase 6: calibration (time models, time ranges, two RAM gaps), freeze

**Status: done on DEV only (LOCO; one Windows laptop on mains power); frozen as tag `models-frozen-v1`. test-v2 and val-v5
sealed and unrun; no real notebook or real-notebook data used. Machine transfer is untested until val-v5.** Pre-registration
`docs/benchmarks/phase6-preregistration.md` (commit `a34747a`, before any Phase 6 number) and Amendment 1 (commit `b385fe1`,
power state; written after the first comparison was read, disclosed there). Results: `docs/benchmarks/phase6/README.md`,
full tables `docs/benchmarks/phase6/phase6_dev.md`, probes `docs/benchmarks/phase6/probes/`.

- [x] 0. Pre-registration: targets (a)-(d), LOCO protocol, split-conformal ranges, min. 8 configurations, learned-model
  margin 10%, failure statement, machine-transfer risk. Amendment 1: every prediction used for fitting is made with a profile
  measured on mains; F recomputed on a mains v2 profile; clarifications (configurations with valid points; policy B applied to
  the stored F's policy-A RAM rows; one candidate for both tiers; learned model must pass at both tiers).
- [x] 1. Machine profile format 3 (`nexus.machine`, `nexus.calibrate`, 41 s): curves over the working set (cold copy and
  streaming read 256 KiB-256 MiB; factorize per row vs distinct keys 100-3M, int and str; object take vs distinct objects;
  argsort / np.sort per n log n vs n; float64 / float32 BLAS vs product size) plus first touch, page-fault cost, CSV field
  costs by type, astype-to-str by source, single-thread BLAS. Measured only on dedicated primitives. Provenance: content id,
  versions, power state at start and end (the CLI refuses to measure on battery). Required input: without a calibrated
  format-3 profile the generic profile (reference machine x2 slower) is used and estimates carry "uncalibrated machine" and
  ranges widened x3. A repeat measurement agreed within a median ratio of 1.00 (worst curve point 0.77 / 1.25).
- [x] 2. Derived time models (`nexus/models/_time.py`); every mechanism probed first (`probes/README.md`, re-run on mains):
  hash cost by distinct count (int 4.7 -> 74 ns/row, str 27 -> 407 ns/row, G = 100 -> 3M) plus the G log G sort of the uniques
  in groupby / astype("category") (explains groupby 2.6x over and astype under at high cardinality); concat of categoricals with
  DIFFERENT categories materialises `str` pointers (12-14 ns per row and column vs < 1 ns; the category-heavy concat was 5-11x
  under), with an object-take cost that follows the distinct objects (5 -> 65 ns); read_csv per field by type (9-14 ns numeric,
  154-188 ns text or dates; dates are read as text); astype(str) by source (float 368 ns, datetime 177, int 92-97); float32 BLAS
  2.6-3.0x float64. Tier 0 (distinct counts unknown) uses the geometric middle of the extremes. Only the per-operation residual
  was fitted (LOCO).
- [x] 3. Ranges: LOCO split-conformal on log residuals per operation and tier (90% nominal); generic band (95%, flagged) for
  matmul (6 configurations) and numpy.sort (3 with valid time); Tier 2 by normalised scores of its own range.
- [x] 4. Learned residual (gradient-boosted trees, scikit-learn extra): **NOT included** (Tier 1 median log error -7.2%, needs
  -10%; it passed at Tier 0 with -15.6%). Negative result documented.
- [x] 5. RAM: policy B unchanged. Derived and adopted: concat Tier 1 for categoricals with differing categories
  (`moved - codes + 8 n c + 8 n`; OS-peak probe 539 / 831 MiB measured vs 554 / 858 derived; dev Tier 1 median error 7.7% ->
  5.8%, p90 15.7% -> 10.7%; above_high stays 0). Not derived, documented: the select_columns saving (probe: 5% for a unique N:1
  join whose peak is key factorisation, 66% with fan-out, 56% with half overlap; the suggestion re-estimate uses the Tier 0 merge
  model, which charges a left copy; the N:1 probe peaked at 184 MiB, just under the 200 MiB bar). Nothing re-enabled.
- [x] 6. Calibration artifact `src/nexus/calibration/calibration-v1.json` (format 1; provenance: data hashes, git commit
  `b385fe1` = the parent of the commit that ships it, machine profile id `987c455be3cc`, versions, date, 41 fitted parameters
  each with what it was fitted on); loader `nexus/timecal.py` (absent / unreadable / other format: x3 widened band + "no time
  calibration"; pandas outside 3.1: warning once, x2 widened, "unvalidated pandas version"); `nexus-calibrate` CLI (refits from a
  results folder and applies the pre-registered range fallback mechanically; `--local` is opt-in and local only).
  Pandas-internals probe tests (`tests/test_pandas_mechanisms.py`, marker `pandas_mechanisms`: merge left-copy elision, concat of
  categoricals, sorted uniques, read_csv dates as text, hash cost vs distinct count, presized-table page residency, object-take
  cost) and a CI job over pandas 2.0.3 / 2.1.4 / 2.2.3 / 3.0.* / 3.1.1 (only 3.1.1 validated; the rest informational). **Run here
  only on pandas 3.1.1 (9 / 9 pass); no result is claimed for the other versions.**
- [x] 7. Dev evaluation (`python -m benchmarks.phase6_eval --frozen benchmarks/results/tier2-dev-b --derived
  benchmarks/results/phase6-dev-mains --frozen-mains docs/benchmarks/phase6/f_mains.csv --out docs/benchmarks/phase6`).
- [x] 8. Freeze: tag `models-frozen-v1`, `docs/benchmarks/frozen-manifest-v1.md`; held-out paths call `benchmarks.frozen.require_frozen`.

### Pre-registered targets on dev (LOCO; F = frozen models recomputed on a mains profile)
* **(a) time estimates: MET** by the selected D+m. Tier 1: median rel. error 52% -> 25%, p90 146% -> 89%, median log error 0.64 ->
  0.25, same bucket 153 -> 181 points, within one 100% -> 100%. Tier 0: median 53% -> 33%, p90 164% -> 194% (worse), same bucket
  151 -> 154, within one 100%. **Against the stored F (old profile, power unknown) neither D nor D+m met (a) at Tier 0 (159 vs
  158 / 154 same-bucket points) and F would have been kept; the outcome rests on Amendment 1.**
* **(b) ranges: PARTLY MET.** Tier 1 coverage after: astype 95%, drop_duplicates 95%, merge 92% (met); groupby 87%, read_csv 82%,
  sort_values 77%, concat 75% (not met). Tier 0: astype, drop_duplicates 95%, groupby 94%, merge 92% (met); read_csv 82%,
  sort_values 77%, concat 75% (not met). Fallback as pre-registered: concat and sort_values (both tiers) and read_csv Tier 1 keep the
  0.25x-4x band around the calibrated expected value (flag "time range not calibrated"); groupby Tier 1 and read_csv Tier 0 keep
  the conformal range. Generic band: matmul, numpy.sort 100%. Width: Tier 1 3.85 -> 2.10, Tier 0 3.85 -> 4.57. Overall Tier 1
  coverage 89%; 11 of 109 configurations have every point outside the range (listed in the report). Tier 2: coverage 80% -> 93%
  (astype 92%, groupby 93%, merge 95%, read_csv 93%), at a width cost (astype 1.3x -> 11x, groupby 1.3x -> 36x, merge 78x ->
  97x; read_csv 7.3x -> 1.9x); drop_duplicates / sort_values / concat Tier 2 ranges explode (> 2,500x) but are not used at run time.
* **(c) RAM: MET.** above_high 0% at both tiers, per point and per configuration, before and after; coverage unchanged; width
  unchanged except concat Tier 1 1.00 -> 0.85 and merge Tier 1 5.13 -> 5.23 (see regressions).
* **(d) regressions, each with a decision** (vs the mains F):
  - Tier 0 p90 rel. error: astype 102% -> 226%, drop_duplicates 80% -> 171%, read_csv 178% -> 770%, sort_values 94% -> 372%,
    merge 68% -> 82%, ALL 164% -> 194%; Tier 0 median: groupby 82% -> 86%, merge 27% -> 39%; Tier 0 same bucket: groupby 23 -> 15,
    merge 21 -> 20, sort_values 20 -> 18. **Keep**: the candidate is selected for both tiers by the pre-registered rule; the cause
    is Tier 0's geometric middle over unknown distinct counts / column types, now a per-row cost spanning 10-20x (Tier 0 is the
    fallback tier; Tier 1 is what the session runs).
  - sort_values Tier 1 p90 94% -> 372%, same bucket 20 -> 18; concat Tier 1 median 35% -> 38%. **Keep, range falls back to the
    band**; the sort cost of object-heavy frames is not derived (the take of object columns uses the unknown-distinct middle):
    Phase 7 input.
  - read_csv Tier 0 / Tier 1 coverage 94% -> 82%. **Tier 1: band kept (coverage 100%); Tier 0: conformal kept** (band 76%).
  - RAM merge Tier 1 width 5.13 -> 5.23: **keep**; one point whose Tier 1 statistics now finished inside the budget, no model change.

### What was fitted, on what; what was derived; what stays uncalibrated
* Fitted (all on the dev split, 211 valid time points in 109 configurations per tier, LOCO for every reported number; shipped
  values on all configurations): one time residual per (tier, model) (D+m; values 0.32-2.8 at Tier 0, 0.70-1.70 at Tier 1, 1.0 for
  matmul / np_sort), conformal log-quantiles per (tier, model) with >= 8 configurations, the generic band per tier, the Tier 2 score
  exponent per operation (148 accepted fits in 89 configurations) and its generic value. Listed with sizes in the artifact
  (`fitted_parameters`).
* Derived (no fitted constant): every time term of `_time.py` (machine primitives at the working set the step touches); the concat
  Tier 1 RAM for differing categories.
* Not calibrated: time ranges of concat and sort_values (both tiers) and read_csv Tier 1 (band kept by the pre-registered rule);
  matmul and numpy.sort (generic band); the select_columns saving model; Tier 2 RAM; every other RAM model (policy B as before);
  everything off this machine.

### Found on the way (outside this phase's scope; not fixed)
* **Phase 5 risk evaluation used policy-A Tier 1 RAM ranges.** `benchmarks/risk_eval.py` replays the stored `tier1-v3` rows, whose
  Tier 1 `ram_high` is the model's own range for 194 of 323 points (policy B is applied in the pipeline since `c95f674`, after that
  run). The R1-R4 figures reported in Phase 5 as "policy B" are therefore policy A; under B, `high` is larger (recall can only rise,
  false alarms too). Needs a re-run of `risk_eval` on policy-B rows (e.g. `phase6-dev-mains`) before any claim.
* The stored F of 2026-11-16 was made with a profile 30-40% slower than this machine on mains (power state unknown).
* The concat Tier 1 statistic exceeds the 250 ms budget at 10M rows with 3 x 500k categories (Tier 0 kept there).

### Held-out runs (NOT run): exact commands; any model change after the freeze invalidates their held-out status
val-v5 (Linux VM, >= 32 GB; `docs/benchmarks/val-v5-linux-runbook.md`):
```bash
git checkout models-frozen-v1 && python -m benchmarks.frozen check     # must report no problems
pip install -e ".[dev,bench]" && nexus-calibrate-machine --force       # on the VM, mains / server power
CAP=24
python -m benchmarks plan --suite full --splits val-v5 --mem-limit-gb $CAP --max-size 400000000
nohup python -m benchmarks full --splits val-v5 --tiers 0,1,2 --out benchmarks/results/val-v5 \
      --mem-limit-gb $CAP --max-size 400000000 --require-calibrated --no-report > val-v5.log 2>&1 &
python -m benchmarks evaluate benchmarks/results/val-v5 --val \
      --reason "held-out check of models-frozen-v1 (Phase 4d S1-S5; Phase 6 time calibration)"
```
Phase 8a real-notebook test: **no accuracy harness exists yet.** The available held-out command is the static coverage study,
which now refuses to run unless the tree is the frozen stack and records the tag commit:
```bash
git checkout models-frozen-v1 && python -m benchmarks.frozen check
python -m benchmarks.realworld.coverage <folder of .ipynb> --heldout --out docs/benchmarks/phase8a/coverage
```
Any Phase 8a measurement harness written later must call `benchmarks.frozen.require_frozen()` before reading real data; it is a
code change, so it cannot be added after the tag without a new freeze. **Any model change after the freeze invalidates the
held-out status of both runs** (a new freeze, a new tag and new held-out groups would be needed).

### Next steps
1. Run val-v5 on the Linux VM from the tag (commands above); read once.
2. Write the Phase 8a accuracy harness (calls the freeze guard) BEFORE touching real notebooks; freezing it means a new tag.
3. Phase 7 inputs: sort_values time of object-heavy frames; Tier 0 time where distinct counts are unknown; a cheaper concat
   category comparison; the select_columns re-estimate at Tier 1 (left-copy elision); re-run the Phase 5 risk evaluation on
   policy-B rows.

## Phase 6b: housekeeping around the freeze

**Status: done. The tag `models-frozen-v1` (commit `c3e3ee0`) is unchanged; no model, calibration artifact, profile format,
policy or threshold changed; test-v2, val-v5 and real notebooks untouched.**

- [x] 1. **Freeze guard narrowed to a manifest-based check** (`benchmarks/frozen.py`): it compares the SHA-256 (LF) of every
  file that defines the predictions with the tag's own copy and aborts if one differs, is missing, or a new file matches a
  frozen pattern (tests for all three). Frozen: the operation models, analyzer, state, Tier 1 statistics, registry, pipeline,
  deadlines, guard, range policy, controller and Tier 2, risk engine, time calibration, time buckets, machine profile format
  and measurement, the calibration artifact and reference profile, the suggestion thresholds (38 files at the tag). **Added on
  2026-11-21 at the user's request:** `src/nexus/measure.py` and `tests/test_measure_validation.py` (40 files). Outside:
  docs, benchmarks and evaluation scripts, CI, `.gitignore`, other tests, `pyproject.toml`, UX modules, the Phase 8a harness.
  `docs/benchmarks/frozen-manifest-v1.md` lists the files and hashes and records that the scope changed after the tag;
  `git diff models-frozen-v1` on all 40 files is empty. **A new evaluation harness (Phase 8a) no longer needs a new freeze.**
- [x] 2. `.gitignore`: notebooks ignored except `examples/**/*.ipynb` (commit `c438517`); the guard passes.
- [x] 3. `nexus-calibrate-machine` now runs `nexus/calibrate_cli.py` (the frozen `calibrate.py` is unchanged): refuses only on
  positively detected battery (unless `--allow-battery`), warns and records `power: unknown` without a battery sensor or on a
  sensor error (VMs, servers); 10 tests with faked power sources. Benchmark runs record `power` in `meta.json`.
- [x] 4. **Risk engine re-evaluated on policy-B ranges** (`docs/benchmarks/phase5-risk-policyB/`): R1 recall 100% MET; R2 pooled
  false alarms 25.0% (<= 30%) but **R2 FAILED per operation: merge 58.8%, read_csv 78.0% (> 50%)**; R3 HIGH_RISK precision
  98.6% MET; R4 0 UNKNOWN MET. **The risk engine does not meet all of its pre-registered criteria.** Errata added to the Phase 5
  section and the Phase 5 pre-registration. Candidate risk-v2 fixes (incl. a per-operation policy for read_csv) are dated
  hypotheses for a fresh split AFTER the held-out runs, never on held-out data.
- [x] 5. **Tier 1 fallback rate under scarce CPU** (`docs/benchmarks/phase6b/fallback_rate.md`, `benchmarks/fallback_rate.py`;
  information only): on the 249 dev points of the six operations with Tier 1 statistics, fallbacks to Tier 0 on the 250 ms
  budget: 16 cores 1 (0.4%); 2 dedicated cores 2 (1%); 2 cores with 2 competing busy loops 28 (11%: concat 41%, merge 22%,
  drop_duplicates 19%, others 0%). The merge fallbacks are the fan-out / low-overlap joins, where Tier 0's median RAM error is
  55% vs 8% at Tier 1 (policy B keeps the high). **Confounded: the 2-core run was on battery and the contended run started on
  battery and ended on mains (run at the user's instruction).**
- [x] 6. **Phase 6 pre-registration Amendment 2** (commit `9fa3b8f`, before any VM run): val-v5 time on the Linux machine is a
  transfer test; success = time bucket within-one >= 95%; same-bucket, errors and bias reported without a bar; bias shifts
  reported, not corrected.

### Needs a decision
1. **R2 failed:** keep the frozen risk engine (and say so in every report) or plan risk-v2 on a fresh split after the held-out
   runs; any change is a new freeze.
2. Whether the Tier 1 budget (250 ms, frozen) should become CPU-aware in a later version: under contention 22% of the merge
   points lose the statistics that carry their RAM estimate.
3. Phase 8a: write the accuracy harness (now outside the freeze) before any real notebook is opened.

## Phase 8a: real-notebook accuracy harness, validated, run once

**Status: harness built and validated on synthetic notebooks; run once on the real notebooks; every verdict INCONCLUSIVE.
Evaluation only: NOTHING was tuned on these results and no model, artifact, policy or threshold changed (freeze guard passed at
every run, 40 files). test-v2 and val-v5 untouched.** Pre-registration `docs/benchmarks/phase8a-preregistration.md` (commit
`0ff13f4`, before any notebook was opened). Report: `docs/benchmarks/phase8a/report.md`.

- [x] 0. Pre-registration: valid real point (validated-model estimate, actual above the floors, not failed or censored; RAM valid
  only when the cell raised the kernel's historical OS peak), RAM above_high <= 3% and time within-one >= 95% with a 30-point
  minimum, risk engine at three simulated limits (free RAM, 2048 / 1024 MiB), suggestions counted (never executed), failure
  statement, small-sample caveat (3 notebooks, one author, ML-heavy).
- [x] 1. Read-only inventory (`benchmarks/realworld/inventory.py`, `docs/benchmarks/phase8a/inventory.md`; no code or data
  values): 195 / 380 / 38 code cells; all three import xgboost; missing here: xgboost, rapidfuzz, pyarrow, unidecode, seaborn,
  indic_transliteration, google (Colab); all 7 raw TSV inputs (121-486 MiB) resolve locally.
- [x] 2. Harness `benchmarks/realworld/run_notebook.py`: a spawned IPython `InteractiveShell` per notebook (ipykernel not
  installed), NEXUS loaded with its hook off and the analysis run before each cell outside the measured window (primary
  `Pipeline(tier=2)` controller; secondary Tier 0 = the extension's default), parent-side 2 ms RSS sampler + OS peak counter,
  censoring when the historical peak is not raised, watchdog (70% of free RAM), per-cell timeout, notebook budget,
  consecutive-failure stop, freeze guard and mains-power check at start; records hashes / op names / shapes / numbers only.
- [x] 3. Validation on 6 synthetic notebooks (`benchmarks/realworld/synthetic.py`, 8 tests in `tests/test_realworld_harness.py`,
  `docs/benchmarks/phase8a/harness_validation.md`): a 400 MiB allocation measured 400.0 MiB, 800 MiB within 10%, the censored
  cell censored, failing / shell / watchdog / timeout / consecutive-failure behaviour, refusal on battery and on a modified
  frozen file.
- [x] 4. Real run (user decisions: install xgboost, rapidfuzz, unidecode, seaborn, indic_transliteration; NOT pyarrow, to keep
  the validated string storage): **both Amazon notebooks were stopped by the watchdog at their first large data load** (about 10
  s in; 5.5-5.7 GiB free on the laptop, cap ~3.9 GiB); multiseed_exp skipped (Colab-only). Valid points: **2 RAM, 1 time** (both
  `read_csv` cells): RAM 0 / 2 above high, bias 0.56; time 1 / 1 within one. **Verdicts: RAM INCONCLUSIVE, time INCONCLUSIVE;
  risk R1-R3 no claim (too few positives).** Risk: 2 WARN (false alarms at the free-RAM limit), 1 UNKNOWN (no estimate; that cell
  was the one killed). Suggestions: 0 shown.
  *Superseded number (Phase 6d, 2026-11-22; original kept above):* the run used the corrupted machine profile (Phase 6d audit,
  `docs/benchmarks/phase6d/profile_audit.md`). With the restored profile the time point's expected value is **7.49 s** (was
  8.69 s; measured 8.45 s): still 1 / 1 within one and in the same bucket, error 11.3% (was 2.9%). RAM unchanged; verdicts unchanged.
- [x] 5. Candidate gaps (proposals only, fresh split + new freeze needed): the cell combination takes the MAX of expected values
  where several retained loads SUM (2 / 2 costly cells, bias 0.56); the cell high is the SUM of Tier 0 highs (17-29 GiB for 3.8 GiB
  used); `read_csv` Tier 1 refuses `sep=` / `dtype=` (every TSV read stays at Tier 0); unmodelled operations (fillna, copy, apply,
  explode) on large frames; the extension's default is Tier 0.

### Needs a decision
1. A real-notebook run that gets past the loading cells needs more free RAM (close other programs) or the Linux VM; the harness,
   data paths and the pre-registration are ready. A second run on the same notebooks is still evaluation only (the first run's
   results have now been read, so they are no longer held out for anything tuned afterwards).
2. Whether the extension should default to Tier 1 (`%load_ext nexus` currently runs Tier 0).

## Phase 6c: bounded derived fix round, then `models-frozen-v2`

**Status: done on DEV; frozen as `models-frozen-v2`. The Amazon notebooks are dev data (opened in Phase 8a; these fixes are
motivated by them). test-v2 and val-v5 sealed and unrun; nothing tuned on them. Risk-engine thresholds, policy B, the guard,
the Phase 5 / 6 rules and the calibration artifact are unchanged; the Phase 5 R2 failure is NOT addressed.**
Pre-registration `docs/benchmarks/phase6c-preregistration.md` (commit `91581ac`, before any change); results
`docs/benchmarks/phase6c/README.md`; probes `docs/benchmarks/phase6c/probes/`.

- [x] 0. Pre-registration (four items only; derivation + probe at >= 200 MiB; multi-statement benchmark with a frozen held-out
  part; regression rule; failure statement).
- [x] 1. **Cell-level peak model** (`nexus/cellpeak.py`, `nexus/models/_output.py`, used by `risk.assess`): max over operations of
  retained outputs + temporaries + the operation's own peak, in statement order, for low / expected / high; `del` releases,
  rebinding does not, expression statements are temporary; loops / functions / try / with / comprehensions fall back to the v1
  aggregation with a flag. Derived; probe: measured = retained + current on all 7 cells (1.00).
- [x] 2. **read_csv Tier 1** with a one-character `sep` / `delimiter` and `header` 0 / None (probe: identical cost). `dtype`,
  `usecols` and `nrows` were derived but CONTRADICTED by the probe (0.68x, 0.22x, 0.37x) and are not adopted: Tier 0 kept, the
  display says "statistics unavailable (unsupported arguments)". The probe also showed that the v1 model's 1.6 x file-bytes term
  is not whole-file tokenizer memory (a Phase 7 input).
- [x] 3. **`copy` and `fillna` models** (`nexus/models/copy_fillna.py`): copy = moved bytes (+ the dtype groups a fragmented
  frame's copy consolidates again); fillna(scalar) = blocks holding a NaN + 4 bool masks (`Block.fillna` -> `Block.where`);
  dict = the named columns. Run 1 of the probe contradicted the first derivations (1.75x, 1.33x); the pandas source explained
  both and run 2 matched exactly (1.00). fillna on pandas-3 `str` / extension columns (2.45x, not derived) is refused.
- [x] 4. **Extension defaults**: `%load_ext nexus` runs Tier 1 (`DEFAULT_TIER = 1`), `%nexus tier 0|1|2` (Tier 2 dry runs
  opt-in), and a Tier 0 fallback is shown as "reduced-accuracy estimate: statistics unavailable (reason)" (no estimate or risk
  class changes).
- [x] A. **Multi-statement benchmark** (`benchmarks/multicell/`, split v1 frozen: 22 dev / 11 held-out configurations; 44 / 22
  cells): dev new-model above_high **0% of cells, 0 of 22 configurations: bars MET**; bias 1.13, median error 12.6%, coverage
  63.6% (36% below `low`), width 2.87 (v1: bias 0.99, error 17.8%, coverage 93%, width 5.84). **Held-out part run once on
  2026-11-22: bars MET (0 of 22 cells, 0 of 11 configurations); outcome and caveats in "Phase 6c follow-up" below.**
- [x] B. **Regression on all dev data** (`docs/benchmarks/phase6c/regression_dev.md`): RAM above_high 0% everywhere before and
  after. Regressions listed: drop_duplicates Tier 1 RAM width 0.775 -> 0.788 and time coverage 100% -> 94.7%, concat Tier 1 RAM
  width 0.847 -> 0.869, groupby (float only). Cause: run-to-run Tier 1 sample sizes and two budget fallbacks at 10M rows; those
  operations' files are identical to v1. **Decision: keep.**
- [x] D. **Real notebooks on 22% subsamples (DEV, information only)** (`docs/benchmarks/phase6c/realworld_dev.md`): 74 / 30 cells
  executed (Phase 8a: 9 / 4); 8 valid RAM points (bias 0.94, median error 22.5%, 1 above high), 9 time points (within-one
  88.9%); 49 of 56 cells with a detected operation UNKNOWN; multi-load cells 0.73x / 0.91x (Phase 8a: 0.56x).
- [x] 7. Freeze `models-frozen-v2`; manifest `docs/benchmarks/frozen-manifest-v2.md` (v1 kept in `frozen-manifest-v1.md`); the guard
  checks against v2 (`nexus/cellpeak.py` added to the patterns; the new models are under `models/*.py`).

### Bug found and fixed (Phase 6b test)
`tests/test_power.py` called `monkeypatch.undo()`, which also undid the conftest's isolation of the machine-profile path: every
full test run since Phase 6b overwrote the user's real profile with a 1-second quick profile measured on battery. RAM figures and
Tier 1 statistics are not affected; time estimates computed after such a run were (the Phase 6c regression time comparison until
the profile was restored, and very likely the single valid time point of Phase 8a). Fixed: the test restores only what it
replaced, the real profile was restored from the shipped reference (the same mains measurement, id `987c455be3cc`), and a
session-wide fixture now fails the test run if the user's profile file changes.

### What remains uncovered (no model; detection-only on the real notebooks)
set_index (16 cells), value_counts (9), apply (9), sample (7), explode (4), duplicated (3), describe (3), join (3), map (3),
sort_index (2); fillna on `str` / extension columns; operations on frames created earlier in the same cell (e.g. load then
merge); `pd.concat` of calls; read_csv with `dtype` / `usecols` / `nrows`; the extension-array fillna path.

### Held-out runs (NOT run); any model change after `models-frozen-v2` invalidates their held-out status
val-v5 on the Linux VM (>= 32 GB; runbook `docs/benchmarks/val-v5-linux-runbook.md`):

    git checkout models-frozen-v2 && python -m benchmarks.frozen check
    pip install -e ".[dev,bench]" && nexus-calibrate-machine --force
    python -m benchmarks plan --suite full --splits val-v5 --mem-limit-gb 24 --max-size 400000000
    nohup python -m benchmarks full --splits val-v5 --tiers 0,1,2 --out benchmarks/results/val-v5 --mem-limit-gb 24 --max-size 400000000 --require-calibrated --no-report > val-v5.log 2>&1 &
    python -m benchmarks evaluate benchmarks/results/val-v5 --val --reason "held-out check of models-frozen-v2"

Phase 6c multi-statement held-out cells (22), on this machine, mains power, once:

    git checkout models-frozen-v2 && python -m benchmarks.frozen check
    python -m benchmarks.multicell.run run --heldout --reason "Phase 6c held-out check of the cell model"
    python -m benchmarks.multicell.run evaluate --heldout --reason "Phase 6c held-out check of the cell model" --out docs/benchmarks/phase6c

A future FRESH real-notebook test (notebooks never opened; a new pre-registration first; no `--dev`):

    git checkout models-frozen-v2 && python -m benchmarks.frozen check
    python -m benchmarks.realworld.inventory <folder> --out docs/benchmarks/phase8b/inventory.md --json benchmarks/results/realworld/inventory.json
    python -m benchmarks.realworld.run_notebook <copy of a notebook> --out benchmarks/results/realworld/<name> --tier 1

### Next steps
1. The held-out runs above, each once.
2. Phase 7 inputs: models for set_index / value_counts / apply / explode; operations on frames created in the cell (virtual
   state); the read_csv chunk-term structure; fillna / copy on extension dtypes; risk-v2 (fresh split, after the held-out runs).

## Phase 6d: housekeeping outside the freeze

**Status: done. No file in the `models-frozen-v2` manifest changed (guard: 0 problems). test-v2, val-v5 and the multicell
held-out part sealed and unrun. No new measurements except the determinism repeat (predictions only, mains).**

- [x] 1. **Profile-bug audit** (`docs/benchmarks/phase6d/profile_audit.md`, `benchmarks/profile_audit.py`). Made with the
  corrupted profile: the 6b fallback runs, the Phase 8a run, the 6c multicell dev predictions and the 6c regression re-run.
  Made with the restored profile: the 6c `_sub` real-data check. Made before the bug: the calibration artifact, the reference
  profile and Phase 6. Prediction-only re-runs with the restored profile reproduced RAM exactly (0 of 1,188 rows differ); stored
  times were off by a median 1.1x-2.7x (0.5x-33x). **Only one reported number changes: the Phase 8a time point, 8.69 s -> 7.49 s**
  (measured 8.45 s; still within one bucket; verdict unchanged). Dated superseded-notes added (originals kept) in
  `phase8a/report.md`, `phase6b/fallback_rate.md`, `phase6c/multicell_dev.md` and `phase6c/regression_dev.md`, and in Phase 8a above.
- [x] 2. **Held-out environment check** (`benchmarks/heldout_env.py`, `tests/test_heldout_env.py`). `benchmarks full` on a
  protected split, `multicell.run --heldout` and `run_notebook` without `--dev` call `require_profile()` after the freeze
  guard. It refuses on battery. On the reference laptop it requires profile id == the reference `987c455be3cc`. On any other
  machine (identity = platform / processor / cpu_count) it requires a full (not quick) profile, measured on mains, at most 12 h
  old (i.e. `nexus-calibrate-machine --force` in this session), and records its id. Every result row records `profile_id`
  and `power`; the runner refreshes `power` per point. The val-v5 runbook explains the check.
  *Fix (Phase 6d, 2026-11-22; the 12 h rule above applied to EVERY invocation, which would refuse a 20-30 h val-v5 run on
  resume or after a pilot):* `require_profile(run_dir)` now applies the 12 h / full / mains rule only to the FIRST invocation of
  a run and pins the profile (id + SHA-256 of the profile file) in the run's `meta.json` (`heldout_profile`; the runner keeps it
  through its meta rewrites). Every later invocation (resume, pilot -> full) requires the pinned id and an unchanged file and
  ignores the age; a changed id or file aborts with a message (restore the file or start a new run). Battery and freeze-guard
  aborts unchanged. Tests: first call, resume after 30 h, pilot then full through the real runner (synthetic protected-group
  points), profile changed mid-run (new id; same id with a changed file), battery on first and resumed calls.
- [x] 3. **CI** (`.github/workflows/ci.yml`): every checkout uses `fetch-depth: 0` and `fetch-tags: true`, so the freeze-guard
  tests run on a fresh clone. When neither tag is present they skip with a message saying so. The pandas-mechanisms matrix
  gains the copy, fillna (block copy, 4 masks) and extension-text checks next to factorize / hash-table residency. Run here:
  pandas 3.1.1 only (13 / 13 pass). **No CI run has happened yet (no remote configured), so no other version has a result.**
- [x] 4. **Determinism, information only** (`docs/benchmarks/phase6d/determinism.md`, `benchmarks/determinism.py`). Tier 1 was run
  10 times on each of 30 dev inputs (<= 3M rows, 5 per operation), each run in a fresh process, on mains. The Tier 0 fallback
  differed in 0 of 30 points. RAM `expected` was identical on 29 / 30 points (one drop_duplicates point: 1.0% spread); `high`
  never moved; time moved by <= 0.36%. The drop_duplicates sample size varies (median spread 12%), but the estimate barely
  reacts. Statistics took <= 0.17 s. Sizes above 3M (where the 6c budget fallbacks occurred) are not covered.
  **v3 proposal (not implemented):** seed the sampler from the cell hash and fix the sample size per operation.

### Next steps
1. Push (remote, master, both tags) and check the Actions run: lint and the test matrix green, the freeze-guard tests run (not
   skipped), and the pandas-mechanisms results per version (only 3.1.1 is validated; the others are informational).
2. The held-out runs listed under Phase 6c, each once (the new profile check applies).
3. Information only: repeat the determinism check at 10M rows.

## Phase 6c follow-up: the multi-statement held-out outcome (outside the freeze)

**Status: done. No model, threshold or frozen file changed (guard: 0 problems). No new held-out measurement. The 22 held-out
cells were run once on `models-frozen-v2` (2026-11-22) and read; they are dev data from now on. test-v2 and val-v5 sealed and
unrun.** Details: `docs/benchmarks/phase6c/heldout_followup.md`; report `docs/benchmarks/phase6c/multicell_heldout.md`.

- [x] 1. **Held-out outcome, as it came out** (new cell model vs v1 aggregation, 22 cells / 11 configurations):

  | | new (cellpeak) | v1 (combine) |
  |---|---|---|
  | above_high | **0 of 22 cells, 0 of 11 configurations: bars MET** | 0 / 0 |
  | bias | 1.17 | 1.00 |
  | median error | 17.2% | 6.0% |
  | coverage | 63.6% (36.4% below `low`) | 86.4% |
  | width | 3.04 | 6.05 |

  Caveats: (a) 0 of 22 bounds the true above-high rate only at **~13%** (one-sided 95% Clopper-Pearson 12.7%; 0 of 11
  configurations: 23.8%), so MET does not show a rate <= 3%. (b) **The median-error ranking flipped**: dev 12.6% (new) vs
  17.8% (v1), held-out 17.2% vs 6.0%. The new model's gain is the halved width, not a lower point error. (c) Coverage is 63.6%
  on both dev and held-out, with every miss below `low`. (d) Bias 1.17 (over-prediction). (e) Six cells have operations
  without an estimate: merge on a frame made in the cell x2, concat of calls x2, `fillna(0)` on pandas-3 `str` columns x2.
- [x] 2. **Report formatting fix** (`benchmarks/multicell/run.py`, outside the freeze): `actual` is printed in MiB and
  `v1_bias` as a ratio; both were printed as percentages before. Test: `test_multicell_report_formats_mib_and_ratio_columns`.
  The held-out report was regenerated from the STORED results (access logged: "formatting fix only, no re-measurement"); no
  figure changed. `multicell_dev.md` has the same display bug but was not regenerated, because that would drop its
  dated Phase 6d note. To read its `actual` (MiB) and `v1_bias` (ratio) columns, drop the % sign and divide by 100.
- [x] 3. **Information only, from stored results + a prediction-only re-run** (22 / 22 reproduce the stored estimates exactly;
  `docs/benchmarks/phase6c/probes/p_heldout_followup.py`):
  (a) The six uncovered cells are **never OK**. They are HIGH_RISK / WARN at small simulated headrooms and UNKNOWN once
  `high <= 0.85 x headroom`. No cell is UNKNOWN while its actual exceeds the headroom.
  (b) **Retained-load terms are exact** (61.0 / 91.6 MiB per 1M rows = arithmetic truth). The load templates' bias is the
  **read_csv Tier 1 peak term: 1.22x (num) / 1.25x (wide) per load**, the known 0.84 band. The same implied plain-load
  peak (394.5 MiB at 1M) comes out of three templates. The read_csv term does NOT explain the non-load biases (copy_fillna 1.17,
  chain 1.14, rebinding / astype_groupby 1.11).
  (c) loads3_tsv: `usecols` causes **~80%** of the error (b's retained 240.7 vs 15.3 MiB true); the rest is the Tier 1 band.
  load_dtype_nrows: **~70%** comes from the Tier 0 fallback the arguments trigger, ~23-25% from the argument content, and
  ~7% from the Tier 1 band (that last split assumes the band also holds for a truncated read).
  **Proposals only** (Phase 7, each a new derivation + probe + new freeze, validated on fresh data): re-derive the read_csv
  transient term per converted column, which covers the 0.80-0.82 band and `usecols`; add the arithmetic retained term for
  `usecols` / `dtype` / `nrows`; give `nrows` its own chunk term; name the uncovered operation in the UNKNOWN wording.
- [x] 4. PROGRESS, lint, tests; freeze guard re-checked.

### Next steps
1. A future held-out check of the cell model needs a NEW group (multicell split v2), since this one is now dev.
2. Phase 7 inputs above (read_csv transient term; read_csv argument terms; the non-load biases of copy / sort_values Tier 0).
3. Unchanged from Phase 6d: push and check CI; val-v5 on the Linux VM once; determinism at 10M rows.

## Phase 7a: diagnosis and pre-registration for freeze v3

**Status: done. No file in the `models-frozen-v2` manifest changed (guard: 0 problems; `git diff models-frozen-v2` on the
manifest files is empty). Mode B: val-v5 sealed and unread (the held-out Linux run for v3); test-v2 sealed. No held-out value
read. All probes on mains power (one run found the laptop on battery, refused, and was re-run once it was plugged in).**
Details: `docs/benchmarks/phase7a/README.md`; probes and raw outputs `docs/benchmarks/phase7a/probes/`; pre-registration
`docs/benchmarks/phase7-preregistration.md` (commit `549b390`); held-out designs `docs/benchmarks/phase7a/heldout_design.md`.

- [x] 0. Pre-flight: guard 0 problems; tags v1 and v2 present; no notebook / dataset / output tracked (the derived Phase 8a
  notebook metadata is kept, by the owner's decision). **CI: not run; no remote configured** (open).
- [x] 1a. **read_csv**: pandas 3.1.1 reads local files >= 5 MiB with a threaded PARALLEL reader (min(cpus, 6, available)
  workers). Its peak is **file bytes + 2 x values** (1.003-1.018 on 13 numeric variants, incl. `sep`, `header`, `na_values`,
  float32); a `dtype` dict gives F + V + worker buffers (1.008). `usecols` / `nrows` / `parse_dates` use the serial reader: the
  derived chunk term over-estimates it (0.71-0.92), and `parse_dates` is 1.36. Text columns are not derived (1.05-1.26). The
  frozen formula measures 0.78-0.80 on numeric files, which is the 1.22-1.25x held-out over-prediction. The first (low_memory)
  hypothesis was contradicted and is kept in the probe's docstring.
- [x] 1b. **Non-load bias** (tracemalloc + OS prefix peaks, 4M / 10M rows): the merge OUTPUT term ignores pandas 3's left
  elision (30.5 vs 91.8 MiB retained); rebinding releases the old object, which the cell model keeps; `copy` Tier 0 expected
  counts string objects (213.6 measured vs 366). astype_groupby is exact at 10M (1.00).
- [x] 1c. **Frames created in the cell**: shapes / dtypes are enough for concat (1.00), copy and sort, and bound fillna. Merge
  (3.68x / 0.53x with shapes, 1.22x / 1.06x with statistics) and groupby (2.65x vs 1.15x) need column statistics. The read_csv
  sample gives NaN presence correctly and a wide key-cardinality range. The first run was censored (setup peak above the
  operation's); it was re-run with pickled frames, and the censored output is kept.
- [x] 1d. **Coverage candidates** (bar fixed before the run: every variant +-15%): ufunc `apply` 1.000 and `Series.explode`
  1.136 pass. set_index (0.003: no copy in pandas 3), value_counts (1.40 / 2.14), DataFrame.explode (1.33), apply with Python
  functions (2.19 / 1.25) and text fillna (1.33 / 1.30) are contradicted and stay uncovered.
- [x] 1e. **Determinism**: identical estimates whenever statistics ran (the seeds are constants). The non-determinism is the
  budget gate: merge at 10M falls back in every condition, and merge at 3M flips on 2 contended cores. One native child crash
  happened; its group was re-run alone, with identical results.
- [x] 1f. **Risk v2** (stored dev data; rule committed first, `f8e4eba`): **C3 selected** (read_csv and merge WARN on their own
  Tier 1 high). R1 100%, 0 misses added, R2 pooled 25.0% -> 17.7%, merge 58.8% -> 11.8%, read_csv 78.0% -> 44.1%, R3 98.6%.
  This is a dev selection.
- [x] 2. **Pre-registration** committed before any model change and before the v2 split existed. It holds the scope (1)-(5),
  per-item criteria and failure rules, RAM above_high <= 3% per point AND per configuration with 95% bounds, time within-one
  >= 95%, R1 >= 98%, R2 pooled <= 30% and per operation <= 50% (a repeat failure = FAILED), coverage v3 - v2 >= 10 points on a
  fresh notebook set, and what fails the whole v3.
- [x] 3. **Held-out designs**: (a) multi-statement group v2 (`benchmarks/multicell/cases_v2.py`, `split_v2.json` committed in
  `ed7bb6a` after the pre-registration). It has 15 templates and 43 configurations; 15 configurations / 30 cells are held out
  (new sizes 1.5M / 3M, new seeds, new `text` / `lists` shapes); the runner takes `--version 2` and logs to
  `docs/benchmarks/phase7-heldout-access-log.md`. (b) No suggestion held-out (no rule in scope). (c) val-v5 as is (the VM must
  have > 1 vCPU: read_csv now depends on the CPUs). (d) The Phase 8b notebook protocol: you collect >= 30 notebooks from >= 10
  other authors, licences checked, datasets <= 1 GiB, kept outside the repository; its own pre-registration comes first.
- [x] 4. README, PROGRESS, lint, tests, guard.

### Needs a decision
1. Push to a remote so CI runs once (both tags).
2. Accept that the v3 read_csv estimate depends on the CPUs available to the process (parallel vs serial reader)?
3. Allow the one pre-registered second (zero-copy) derivation for set_index in Phase 7b, or leave it uncovered?
4. Collect the Phase 8b notebooks (`heldout_design.md` (d)).

### Next steps
Phase 7b on dev: the change list in `docs/benchmarks/phase7a/README.md`, each derived, probed and regression-checked. Then
freeze `models-frozen-v3`, and run each held-out set once (multicell v2 here, val-v5 on the VM, Phase 8b after its own
pre-registration).

## Phase 7b: v3 scope implemented and evaluated on DEV (freeze prepared, NOT tagged)

**Status: implemented and evaluated on dev; `models-frozen-v3` NOT tagged (owner reads the dev results first). test-v2,
val-v5 and the v2 multi-statement held-out part sealed and unread.** Details, commits, probes, dev tables, freeze steps
and held-out commands: `docs/benchmarks/phase7b/README.md`. The later dev-only steps ran on battery by the owner's decision
(`--allow-battery`, recorded); their timing figures are battery-throttled and not usable for calibration or timing claims.

- [x] Harness: child timeout + faulthandler, a crash is a harness event (`benchmarks/childproc.py`); the Phase 7a native
  crash did not reproduce (0 / 50).
- [x] (1) read_csv reader-path model (parallel `F + 2V` 1.002-1.005, dtype dict 1.008, serial range 0.98-1.03, unknown
  path: range), Tier 1 for usecols / nrows / numeric dtype / na_values; the path equals pandas' on 48 / 48 cases (CI
  mechanism test). Dev: read_csv Tier 1 bias 1.22 -> 1.09, median error 22% -> 13%.
- [x] (2) non-load bias: merge output term (0.999-1.003), consolidation check (copy 1.000), conservative rebinding release
  (1.002; aliasing tests). Multi-statement dev cells: bias 1.15 -> 1.00, median error 14.6% -> 1.1%, coverage 64% -> 89%.
  **Dev criterion "above_high still 0 cells": FAILED** (2 of 66: copy_fillna/mixed, an uncovered text fillna no longer
  masked by v2's copy over-prediction). Owner's decision: freeze with it reported as FAILED.
- [x] (3) **Determinism: NOT achieved.** The deterministic gate failed its pre-registered rule (deadline fired after
  admission on 41% of 2-core inputs > 10%) and was reverted; the cell-seeded sampler stays. Final code: 16 CPUs 0 / 28
  points flip; 2 contended CPUs 12 / 28 flip; two same-tier spreads remain (findings).
- [x] (4) Risk v2 (C3) + named UNKNOWN. Dev: R1 100% (1119/1119), R2 pooled 25.0% -> 17.1%, merge 58.8% -> 9.4%, read_csv
  78.0% -> 39.0% (**R2 passes on dev**), R3 98.7%, R4 0 UNKNOWN pairs.
- [x] (5) Frames created in the cell (shapes / dtypes, Tier 0, UNKNOWN when the shape is unknown); `apply(np.<ufunc>)`
  (1.000-1.001); `set_index` second attempt passed (zero-copy). **Not adopted:** Series.explode (1.27-1.61), value_counts
  second attempt (0.34, 0.55). Static coverage on the Amazon notebooks 31.7% -> 45.9% (an upper bound that overstates v3:
  name matching counts every `apply` / `set_index`).
- [x] Dev-only `--allow-battery` (`benchmarks/powerguard.py`), refused for held-out runs and calibration.
- [ ] Freeze `models-frozen-v3` (guard switch, manifest, fresh-clone check, tag): after the owner has read the dev results.

### Needs a decision
1. Tag v3 (after reading `docs/benchmarks/phase7b/README.md`).
2. Enlarge the v2 multi-statement held-out group (a new split version before the tag), or keep 15 configurations.
3. `evaluate --val` must replay R1-R3 before the val-v5 run (tooling outside the freeze).
4. `nexus-calibrate-machine` keeps its own Phase 6 `--allow-battery` (in a frozen file, unchanged); remove it in a later freeze?
5. The Phase 8b coverage measure: run-time "has an estimate" or a static check including the arguments (name matching
   overstates).

## Phase 7c: pre-tag work (no tag; no frozen-set change)

**Status: done; `models-frozen-v3` NOT tagged; the 9 frozen files differing from v2 are exactly the Phase 7b changes (guard
below). val-v5, test-v2 and the multicell v2 / v3 held-out parts sealed and unread.**

- [x] 1. Information only (DEV, prediction only; `docs/benchmarks/phase7c/uncovered_risk.md`): 8 v1 cells contain an
  uncovered operation (6 concat-of-loads, 2 copy_fillna/mixed). None is ever OK at any simulated headroom (64 MiB-8 GiB), no
  overrun is missed, and every UNKNOWN names the uncovered operation. The two cells above high are HIGH_RISK where their actual
  exceeds the headroom and UNKNOWN elsewhere.
- [x] 2. Enlarged held-out group: multicell **split v3** (pre-registration amendment 1, `0db37ed`, committed before the split
  file). 16 templates x 6 shapes, two configurations held out per template: **32 configurations / 64 cells**. New sizes
  1.25M / 2.5M, seeds 21-23, new shapes `narrow` / `textwide`. Digest-frozen, never run. Criteria: above_high <= 3% per
  cell and per configuration with the 95% upper bound (0 / 64 -> 4.6%, 0 / 32 -> 8.9%), and the uncovered-operation rule.
- [x] 3. `evaluate --val` replays R1-R3 (`risk_eval.section`); on stored dev data it reproduces the Phase 7b figures.
- [x] 4. `docs/benchmarks/phase8b-preregistration.md` (DRAFT): run-time coverage as the primary measure, static name
  matching as an overstating secondary one, and the fields the owner fills in (sources, selection rule, licences, sizes).

### Known limitations of v3 (as of Phase 7c, before the tag)

* **Determinism is NOT achieved on contended machines.** The deterministic statistics gate failed its pre-registered rule:
  the hard deadline fired after admission on 12 of 29 2-core inputs (41%; the bar is 10%). It was **reverted** to v2's adaptive,
  timed gate; only the cell-seeded sampler stays. On the final code (dev, battery-throttled timing), 2 contended CPUs flip 12 of
  28 inputs between Tier 1 and Tier 0, and 16 CPUs flip 0 of 28. Two inputs still vary within the same tier: drop_duplicates on
  10M rows of strings (844-1049 MiB, ~22%) and groupby on 10M rows (0.05%).
* **Item (2) dev criterion FAILED.** 2 of the 66 v1 multi-statement cells are above the v3 high (copy_fillna/mixed: 88 vs 65 MiB
  and 176 vs 130 MiB), because a `fillna` on text columns has no estimate. That is 3.03% of cells and 1 of 33 configurations.
  The risk engine reports both UNKNOWN, or HIGH_RISK where the actual exceeds the headroom, and never OK
  (`docs/benchmarks/phase7c/uncovered_risk.md`). Frozen with the criterion reported as FAILED (owner's decision).
* **Uncovered operations stay uncovered:**
  * value_counts (second attempt failed), explode (Series and DataFrame), apply with Python functions;
  * set_index with text / several keys / append, fillna on text columns, parse_dates, text columns on the parallel
    read_csv path (v2 term);
  * operations on merge / groupby / drop_duplicates results created in the same cell;
  * no column statistics are carried between statements.

  A cell with any of these is UNKNOWN unless the covered part already warns. Its displayed range covers only the
  estimated operations.
* **The read_csv path depends on the CPUs.** The estimate follows pandas' own reader choice: parallel when the file is >= 5 MiB
  and pandas uses more than one worker (min(cpu_count, 6, affinity / cgroup quota on Linux); Windows and macOS ignore
  affinity), serial otherwise. The same call can therefore get a different estimate on a different machine. A pandas without
  the parallel reader gets a range over both paths.
* **One laptop and synthetic data.** Every probe and dev number comes from one Windows 11 laptop (16 logical CPUs, 16 GiB) and,
  apart from the two Amazon notebooks (dev, 22% subsamples), from synthetic frames. Linux is covered only by the planned val-v5
  VM run.
* **pandas 3.1.1 / numpy 2.5.5 only.** The derivations read pandas 3.1.1 source; other versions are informational in CI (the
  pandas-mechanisms matrix), and no result is claimed for them.
* **The R2 result is a dev selection.** Risk v2 (C3) was chosen on dev by a rule written beforehand. Its dev figures (R2 pooled
  17.1%, merge 9.4%, read_csv 39.0%) are not a validation: the claim stands only if val-v5 confirms it, and a failure there
  is reported as a repeat FAILED.
* **Timing figures of the battery runs** (the final dev re-prediction rows, multi-statement evaluation and determinism check)
  are battery-throttled and not usable for calibration or any timing claim.

## Phase 7d: freeze `models-frozen-v3`

**Status: frozen.** The annotated tag `models-frozen-v3` is on the commit that adds `docs/benchmarks/frozen-manifest-v3.md`.
No model, threshold or calibration artifact changed in Phase 7d. The frozen set against v2 is 9 changed and 3 added files
(`models/explode_apply.py` with the ufunc-apply model only, `models/set_index.py`, `cellframes.py`); 46 files are frozen.
val-v5, test-v2 and the multicell v2 / v3 held-out groups are sealed and unread.

- [x] CI, first run (`200157f`), with the guard tests skipped because the tags were pushed after the branch:
  * Python 3.10 resolves pandas 2.3.3: the models and the instrument's validation do not hold. Now report-only.
  * macOS censored a copy in the instrument validation. That step is now report-only on macOS.
  * Ubuntu 3.12: the generator digest differs (numpy's lognormal / pow differ in the last bit between MSVC and glibc;
    fingerprints now hash floats at float32), and the page-fault floor assumed 4 KiB pages (now the largest page size).
  * pandas 2.x mechanism jobs: informational.
- [x] CI, second run (`0d959a2`, tags present): Windows 3.12 and Ubuntu 3.12 had only the expected freeze-guard failure.
  macOS 3.12 had psutil without `cpu_freq`, fixed in `d219563` (outside the freeze). It is checked again by the next CI run.
- [x] Guard switched to v3 (`FROZEN_TAG` in `benchmarks/frozen.py` only); `cellframes.py` frozen; manifest v3 written,
  v2 moved to `frozen-manifest-v2.md` (v1 kept); runbook on v3 / Python >= 3.11.
- [x] **Supported environment:** pandas >= 3.1 (Python >= 3.11) on Windows and Linux. macOS measurement and pandas 2.x
  are unsupported.

### Held-out runs, each ONCE on `models-frozen-v3` (any model change after v3 invalidates their held-out status)

1. Multi-statement group v2, then v3, on this laptop, on mains:

       git checkout models-frozen-v3 && python -m benchmarks.frozen check
       python -m benchmarks.multicell.run run --version 2 --heldout --reason "Phase 7 held-out check of models-frozen-v3 (group v2)"
       python -m benchmarks.multicell.run evaluate --version 2 --heldout --reason "Phase 7 held-out check of models-frozen-v3 (group v2)" --out docs/benchmarks/phase7e
       python -m benchmarks.multicell.run run --version 3 --heldout --reason "Phase 7 held-out check of models-frozen-v3 (group v3)"
       python -m benchmarks.multicell.run evaluate --version 3 --heldout --reason "Phase 7 held-out check of models-frozen-v3 (group v3)" --out docs/benchmarks/phase7e

2. val-v5 on the Linux VM (`docs/benchmarks/val-v5-linux-runbook.md`; Python 3.11/3.12, >= 32 GB, > 1 vCPU). Calibrate
   ONCE, then the pilot and the full run into the SAME folder, with no recalibration in between:

       git clone <repo> nexus && cd nexus && git checkout models-frozen-v3 && python -m benchmarks.frozen check
       python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev,bench]"
       nexus-calibrate-machine --force && cp ~/.cache/nexus/machine.json ~/machine.val-v5.json
       python -m benchmarks plan --suite full --splits val-v5 --mem-limit-gb 24 --max-size 400000000
       python -m benchmarks full --splits val-v5 --tiers 0,1,2 --out benchmarks/results/val-v5 --mem-limit-gb 24 --max-size 400000000 --require-calibrated --no-report --pilot 12
       cat benchmarks/results/val-v5/pilot.json
       nohup python -m benchmarks full --splits val-v5 --tiers 0,1,2 --out benchmarks/results/val-v5 --mem-limit-gb 24 --max-size 400000000 --require-calibrated --no-report > val-v5.log 2>&1 &
       python -m benchmarks evaluate benchmarks/results/val-v5 --val --reason "held-out check of models-frozen-v3"

   (`evaluate --val` includes the pre-registered R1-R3 replay.)

   **Correction (Phase 7d, before any val-v5 run):** run val-v5 from `main` (at or after the commit that adds
   `benchmarks/phase7_verdict.py`), not from the bare tag. The guard must report 0 problems, i.e. the 46 frozen files
   are byte-identical to `models-frozen-v3`. The authoritative verdict is the report's last section, "Phase 7 acceptance
   verdict" (Phase 7 pre-registration, sections 2 and 4: RAM above_high <= 3% per point AND per configuration, time
   within-one >= 95%, R1-R3; < 30 points INCONCLUSIVE). The S1-S5 section is the LEGACY Phase 4d verdict (5% of
   configurations) and is not the v3 acceptance verdict. The uncovered-operation rule does not apply to val-v5 single
   operations. The runbook's plan counts are historical estimates, not pass criteria. Runbook:
   `docs/benchmarks/val-v5-linux-runbook.md`.

3. Phase 8b is protocol work only until the owner completes the marked fields in
   `docs/benchmarks/phase8b-preregistration.md`. Commit the completed protocol and SHA-256 manifest before opening any
   notebook. Then follow its paired sequence exactly: v3 tag first, v4 tag second, separate checkouts/results roots,
   mains power and a per-run profile pin. The evaluator takes both roots and reports only paired run-time coverage;
   static name matching is secondary, labelled OVERSTATING, and runs only after both runtime runs. Do not run the old
   static census-first or single-root commands shown in earlier phase notes.

Push: `git push origin main models-frozen-v3` (the local branch is `main`).

## v3 Windows held-out verdict: FAILED

**`models-frozen-v3` FAILED its Windows held-out check** (Phase 7 pre-registration section 4: RAM above_high > 3% per
cell and per configuration on a multi-statement held-out group). Both groups were run and evaluated once on the v3 tag
(`6e18e33`; freeze guard 0 problems) on the Windows laptop on mains, on 2026-11-23. Reports:
`docs/benchmarks/phase7e/multicell_v2_heldout.md` and `multicell_v3_heldout.md`; access log
`docs/benchmarks/phase7-heldout-access-log.md`. Nothing was re-run or changed after reading them. **No model code
changes in response: v3 is not repaired on these data.**

| group | cells run (measured) | configurations | median error | p90 error | coverage | above high: cells | above high: configurations | verdict |
|---|---|---|---|---|---|---|---|---|
| v2 (Phase 7a design) | 30 (28) | 14 | 15.5% | 92.9% | 71.4% | **21.4%** (6 / 28; 95% upper bound 38.0%) | **3 / 14** (21.4%; upper bound 46.6%) | **FAILED** |
| v3 (enlarged, amendment 1) | 64 (61) | 31 | 7.6% | 69.4% | 72.1% | **14.8%** (9 / 61; 95% upper bound 24.3%) | **5 / 31** (16.1%; upper bound 31.0%) | **FAILED** |

* The bar is <= 3% of cells and <= 3% of configurations. The reports print the runner's older 5% configuration bar;
  both groups fail under either bar. Bias 1.00 in both groups: the expected values are centred, but the upper bound is
  exceeded far too often.
* **Uncovered-operation safety rule (amendment 1): MET in both groups.** 12 (v2) and 8 (v3) cells contain an uncovered
  operation; none was OK at a simulated headroom its actual exceeded.
* **Where the misses are (dev information for v4; no change made):**
  * **v3 above high:**
    * `text_fillna_cols` (4 / 4, uncovered `fillna` on text columns; bias 0.65);
    * `copy_then_fillna` (4 / 4, a copy followed by a `fillna` that is uncovered on text frames; bias 0.75);
    * `set_index_ops` (1 of 3 measured; the zero-copy model predicts 0 MiB).
  * **v3 over-predicted** (below low, not a safety failure):
    * `chain_v3` (bias 1.73: the chain's temporaries are counted as alive);
    * `rebinding_alias` (1.25: the alias keeps the conservative no-release rule, which over-counts here).
  * **v2 above high:**
    * `apply_forms` (2 / 2, an uncovered `apply` with a Python function; bias 0.07);
    * `explode_groupby` (2 / 2, uncovered `explode`; 0.22);
    * `set_index_copy` (2 / 2; 0.00).

    Its `text_fillna` cells were censored or killed (not scored).
  * **Common thread:** a cell whose range covers only its ESTIMATED operations exceeds its high when an uncovered
    operation dominates the peak (the risk class is then UNKNOWN, never OK; the displayed range is not a bound). Add to
    that the `set_index` zero-copy model on these frames.
* **Consumed:** multicell groups v2 and v3 are reclassified as **dev data for v4** (Test-split access log). A v4
  held-out check needs new groups.
* **Still sealed and unrun:** val-v5 (Linux VM) and test-v2. The Phase 7 verdict for val-v5 is computed by
  `evaluate --val` (commit `12e37c0`). A v3 failure on Windows is already final for v3; val-v5 remains informative for
  Linux and for the risk criteria R1-R3.

## Phase 8b dev notebook set (`real_notebooks/`)

* **Five real notebooks with their datasets** (`real_notebooks/notebook1-5.ipynb`, `dataset1-5.csv`) are the Phase 8b
  **dev** set. Their identity is pinned in `real_notebooks/MANIFEST.md`: SHA-256 of every file, plus the source and
  dataset URLs the notebooks themselves state (where a notebook does not say, the manifest says "unknown"). The
  datasets are git-ignored (`real_notebooks/*.csv`), and so are the notebooks (`*.ipynb`).
* **Dev only, for good.** A static AST census (`tools/static_ops.py`: no execution, no data read, no predictions or
  measurements recorded) was run on them and read. Result: 241 code cells, 75 with a pandas / NumPy operation, 18
  with every operation at least partially modelled. The most frequent uncovered operations are `value_counts`,
  `duplicated`, `to_csv`, `describe`, `map`, `reset_index`, `sample` and `apply` with a Python function. The census
  was used to set the **v4 priorities**, so these notebooks can never be held-out data.
* **Phase 8b held-out set:** a fresh batch of notebooks, sealed separately (digests committed before anything else is
  done with it). It gets no census, no static analysis and no reading of its cells before the v4 freeze. Its first
  use is the pre-registered held-out run, logged in the Test-split access log.

## Phase 8c closeout checklist

- [x] Relabel the val-v5 runbook for `models-frozen-v4` and Phase 8 criteria.
- [x] Add the v4 Phase 8 verdict to `evaluate --val`, including W(a)/W(b) scoring and a prediction-only v3 baseline
  command. Multicell partial-cell criteria remain in the separate v4 multicell report.
- [x] Commit Amendment 7 before creating the v4 multicell group; create its digest-frozen metadata only (no inputs or
  outcomes).
- [x] Re-run the 28-input prediction-only deadline check on mains, as information only; all four raw reports are linked below.
- [x] Ruff checks and full pytest suite: 902 passed, 2 tag-dependent freeze tests skipped because `models-frozen-v4`
  is intentionally not created before review.
- [x] Commit and push to `v4-dev` (`03c0b33`); no v4 tag created, pending review.

## Phase 8 (v4) dev progress (`v4-dev` branch; not frozen)

Pre-registration `docs/benchmarks/phase8-preregistration.md` with amendments 1-7. Every number is DEV; no protected
held-out values have been read.

### v4 dev summary

| Pre-registered item | Dev result | Decision / finding |
|---|---|---|
| C. Upper-bound calibration | **PASS on LOCO and W(a); W(b) INCONCLUSIVE** | Final factors are recorded below. LOCO is 0.00% above high per point/configuration; W(a) is 1.000. There are 0 eligible W(b) points (below the 30-point minimum). |
| Regression rule (per operation and tier) | **PASS** | Fresh v4 predictions show 0% above-high for every operation in both tiers across the paired single-op dev points; final LOCO-calibrated results are 0/524 points and 0/239 configurations. See [the paired report](./benchmarks/phase8/final_regression/before_after.md). |
| 1a. Text `fillna` | **PASS** | String and non-string probes are within ±15%; all six flagged dev cells are below calibrated high. |
| 1b. Copy then `fillna` | **PASS** | Probe ratios 1.000–1.020; 14 applicable cells have no above-high result under LOCO. |
| 1c. `value_counts` | **FAILED** | Hash-table residency depends on exact keys; the 1M-unique probe was 1.69x the derivation. Deferred. |
| 1d. `copy` receivers | **FAILED overall; partial adoption** | Five receiver forms passed and were adopted. `head`/`tail` and unmodelled-operation receivers remain no-estimate. |
| 2. `duplicated` | **FAILED** | Second derivation still under-predicted a dense integer-key case (1.294x); deferred. |
| 2. `dropna` | **PASS** | Four fresh OS-peak probes were within the derivation bar; adopted. |
| 2. `reset_index` | **FAILED** | Attempt was invalid because its formula followed the probe output; reverted to named no-estimate. |
| 2. `Series.map` | **FAILED** | Dict and NumPy-ufunc variants exceeded the ±15% bar; remains named no-estimate. |
| 2. `to_numpy` | **FAILED** | Mixed-frame copy passed, but zero-copy cases have no measurable incremental peak under the preregistered bar. |
| 2. Multi-column / dict `astype` | **FAILED** | Same-dtype target columns are over-counted; these forms remain no-estimate. |
| 2. `read_csv(parse_dates=...)` | **FAILED** | Date parsing reduced measured peaks by hundreds of MiB, contradicting the additive derived term. |
| 3. `numpy.zeros` / `numpy.empty` | **FAILED** | Untouched virtual pages produced no measurable incremental peak; no-estimate. |
| 3. `numpy.array` | **PASS, scoped** | Known numeric ndarray inputs with `copy=True` passed; literal/unknown inputs and `copy=False` remain no-estimate. |
| 3. `numpy.linspace` | **FAILED** | The float32 variant was 3.0003x the one-allocation derivation. |
| 3. `sample` | **FAILED** | Random-index workspace made measured peaks 2.064–3.006x the selected-data derivation. |
| 3. `describe` | **FAILED** | Numeric workspace exceeded the derivation and a two-string case was censored; no-estimate. |
| 4. Deferred-operation UNKNOWN behavior | **PASS** | `apply`/Python-function `map`, `to_csv`, `join`, `pd.get_dummies`, and `corr` remain named no-estimate because they are not modelled in v4. Messages are tested; the 46 dev multicell cells with uncovered operations had 0 risk/headroom violations. |
| T. Tier selection and deadline | **FAILED** | The original result was 79/84 (94.05%) contended and 28/84 (33.33%) idle. The post-fallback information-only rerun fired 48/84, 31/84, and 30/84 under 2-core contention (57.14%, 36.90%, 35.71%; pooled 109/252 = 43.25%) versus <=5%, and 44/84 idle (52.38%) versus 0%. Non-firing selection was stable, but the firing bars failed. The 28-input × 3-repeats design is also below the preregistered 30 × 10 minimum. |
| Runtime dev coverage | **FAILED** | Final all-cells result is 14/75 = 18.7%, below 55%; earlier provisional 15/74 (20.3%) is superseded by the full run. |
| Amendment 7 partial-cell display and safety scoring | **NOT EVALUATED ON HELD-OUT DATA** | The output/scoring path and focused tests are included; the v4 multicell group and Phase 8b batch remain sealed and have no outcomes. |
| Section 2 held-out criteria (RAM, time, W, R1-R3, uncovered/partial safety, paired coverage) | **NOT RUN** | val-v5, test-v2, and the fresh Phase 8b notebooks remain unread; the v4 multicell split is metadata-only and unrun. |

Final item C factors (alpha = 0.02, configuration maxima): pooled **q = 1.184** (239 configurations); `read_csv` **q = 1.175** (59 configurations); `sort_values` **q = 1.197** (37 configurations, at sample maximum). Other families use the pooled factor. The final artifact is [upper-v1.json](../src/nexus/calibration/upper-v1.json), computed from the current v4 models; the full dev report is [calibration_final_v4.md](./benchmarks/phase8/calibration_final_v4.md). W(b) on all points is descriptive only (median width 2.10, p90 7.22); the deciding W(b) group has no points.

Adopted v4 operation forms: text/non-string `fillna`, copy-through-`fillna`, the five passing `copy` receiver forms, `dropna`, and known numeric ndarray `numpy.array(copy=True)`. Failed or deferred forms remain named no-estimate; the item rows above give each reason. The main blockers were key-dependent hash-table residency, allocation/workspace terms contradicted by probes, and unmeasurable zero-copy/lazy-page peaks.

The post-fallback rerun found no Tier 1/Tier 0 selection flips among non-firing repeats (0/28 in each of the three contended runs and the idle run); estimate signatures matched for 4, 10, 10, and 13 comparable inputs, respectively. Contended runs also had 24 `memory_limit` worker failures each (72 total), separately counted as not estimated and not as deadline firings; the idle run had none. The 250 ms hard deadline still fires frequently, so the safe default is to show the same operation's Tier 0 estimate with Tier 0 high/policy B and assess risk from it, while recording the firing and excluding it from coverage claims. This is safer than silently showing no estimate for a cooperative Tier 1 timeout, without disguising the failed T criterion; timeouts outside this cooperative path retain the interceptor fail-safe behavior.

Information-only rerun reports: [contended 1](./benchmarks/phase8/tier1_selection_recheck_cores2_1.md), [contended 2](./benchmarks/phase8/tier1_selection_recheck_cores2_2.md), [contended 3](./benchmarks/phase8/tier1_selection_recheck_cores2_3.md), and [idle](./benchmarks/phase8/tier1_selection_recheck_idle.md). Each uses 28 dev inputs × 3 repeats on mains; all deadline firings count as not estimated.

The stored idle rerun's hard-deadline firing share rises with input size: 11/39 (28.2%) at 1M rows, 9/21 (42.9%) at 3M, and 24/24 (100%) at 10M. These are one laptop's dev inputs, not a population rate; no additional prediction run was made for Phase 8d.

**v5 direction:** investigate Tier 2 sandboxed extrapolation as a general fallback for operations without a derived model, with the primary goal of improving operation coverage. Keep the existing safety gate: unknown or side-effecting code must not be executed in the sandbox.

- [x] Item C, upper-bound calibration: procedure and runtime hook (`b954a19`, `777dad2`). Preview on the v3 models:
  LOCO 0% above high per point and per configuration; W(a) 1.000. The frozen factors are computed once on the final v4
  models.
- [x] Item (1a), fillna on `str` columns: **PASSED**. String value 1.000-1.001; the labelled second derivation for
  non-string values passed fresh variants at 1.023-1.048 (`2a730c9`, `9448763`). Its six flagged dev cells are 0 above
  the displayed high under amendment 2 (`docs/benchmarks/phase8/rescore_amendment2.md`). Known: the non-string term
  under-counts by about 1 B/row (22 measured vs 21 adopted, within the bar; not refitted).
- [x] Item (1b), statistics through a copy of a kernel frame: **PASSED** (`06a9eea`). Cell probe 1.000-1.020; the 14
  copy -> fillna dev cells, and all 52 cells new in v4 so far, are 0 above the displayed high (LOCO factor) under
  amendment 2.
- [x] Item (1c) value_counts: **DEFERRED** (third and last attempt failed; no fourth attempt in v4). The
  step-decomposition probe (`p8_value_counts_diag.out`, int64, n = 12M) shows the sort never sets the peak
  (`value_counts()` equals the hash-table step at every cardinality), so the cost is the khash table. The table
  derivation from the pandas 3.1.1 source (presized to roundup32(n) buckets, memset flag array n_buckets / 8 bytes, key
  and value arrays resident only on touched 4 KiB pages, int64 hash `(k >> 33) ^ k ^ (k << 11)`, zero-filled x4 key
  vector) matches u = 50k (1.046) and u = 6M (1.001) but misses **u = 1M by 1.69**. Back-computed from 151 MiB, the
  1M keys touch about 16,384 pages per array; the source's hash gives exactly 8,192 for keys 0..1M. The resident
  memory therefore depends on the exact key values in a way neither the source nor Tier 1 statistics predict. The
  UNKNOWN message names the reason: "memory depends on the exact key values, through the hash table's pages"
  (`nexus.deferred`).
- [x] Item (1d) copy on receivers v3 cannot size: **adopted for the five passing forms** (boolean mask with
  comparisons, `&` / `|` combinations, contiguous column list, reordered column list, `iloc` row slice; probe
  `p8_copy_receivers.out` 1.000-1.002). `head` / `tail` stay NO ESTIMATE: pandas 3.1.1 `head(n)` is
  `self.iloc[:n].copy()`, so the receiver already copies (measured 2.0x the view derivation). Noted for v5; the
  UNKNOWN message names it (`nexus.deferred`). Measurement fixes (`p8_copy_receivers_fix.out`): 10% `loc[mask]`
  1.001, `str`-comparison mask 0.881 (the 12 B/row comparison term slightly over-counts), `tail` 2.0 against the view
  derivation and 1.000 against "the receiver already copies", so `tail` is no-estimate like `head`. The chain
  `df.sort_values(c).copy()` (1038 MiB) is above the sort model's own high (931 MiB); its copy has no estimate, so
  the cell shows no cell range (Rule 1). Model in `copy_fillna.py` (the receiver's cost is the copy's; mask expected =
  high, the selected fraction being unknown); no multicell dev template uses these forms (0 cells changed).

- **Known, deferred to v5:** the v3 `drop_duplicates` hash term likely OVER-predicts at 8M rows (safe side). The
  `duplicated` probe, which reuses it without the take, measured 0.58-0.68 of it (`p8_duplicated.out`). Not changed in
  v4; the `duplicated` diagnostic (amendment 3) locates the term.
- **`tail` copies like `head`** (pandas 3.1.1 `tail(n)` is `iloc[-n:].copy()`; measured 1.000 against "the receiver
  already copies"): `X.tail(n).copy()` has no estimate, and its message names the reason.
- [x] Should `duplicated`: **NOT ADOPTED, no estimate in v4.** First derivation 0.676 / 0.912 / 0.582. Step diagnostic
  (`p8_duplicated_diag.out`): a grown table was charged 1.5x its final size (khash's realloc growth peaks at 1.25x,
  1.5x for a key-only set); the zero-filled x4 uniques vector and a `str` key's object conversion were missing; group
  ids and hashing are separate phases. The one allowed second derivation was committed as `b7217ae`; its retry probe
  and output were committed as `38c9545` and run exactly once (three repeats per variant within that run):
  (`p8_duplicated_b2.out`, fresh variants):
  0.865, 1.127, 1.128, a `str` Series censored, and **1.294 on one dense id-like int key** (under-predicted). As
  with value_counts, the int64 hash clusters, so table residency depends on the key values. The message names it.
  Static coverage ceiling without it: 49.3% (amendment 3 (b): the criterion is recorded FAILED if run-time coverage
  ends below 55%).

- [x] Should `dropna`: **ADOPTED**. The committed derivation used the isna frame, row reduction, and surviving-row take.
  Fresh OS-peak probes passed at 1.001, 1.002, 1.002 and 1.001. Updated static ceiling after the item: 49.3% without
  `duplicated` (60.0% if every remaining item including `duplicated` lands).
- [x] Should `reset_index`: **INVALID ATTEMPT; reverted to named no-estimate.** The committed pre-run probe had no
  derivation, and the model formula was added only after the output. For 8M rows, the RangeIndex `drop=False` output
  was 122.293 MiB while `moved_bytes + 8*n` implies about 183.1 MiB; `drop=True` measured 0.027 MiB while the model's
  1% of moved bytes implies about 1.22 MiB. The probe-file diff added only the main guard, but it does not establish
  that the post-output formula was preregistered. The attempt is invalid under amendment 6; `reset_index` is no-estimate
  in v4 with the reason recorded in `nexus.deferred`. The previously reported 38.7% (29/75) static ceiling included
  this now-invalid model; the corrected adopted-model static upper bound is **28.0% (21/75)**.
- [x] Should `map`: **NOT ADOPTED, no estimate in v4.** The committed first derivation failed: dict mapper 2.127x,
  Series mapper 1.063x, NumPy ufunc mapper 12.992x (OS peaks vs derived; `p8_map.out`). Dict and ufunc variants exceeded
  ±15%, so `map` remains no-estimate with a named mapper-workspace reason. Updated static ceiling: **52.0% (39/75)**,
  below 55% even if every remaining item lands. The final runtime result is recorded below; the target is unchanged.
- [x] Should `to_numpy`: **NOT ADOPTED, no estimate in v4.** The mixed-frame conversion measured 229.004 MiB against
  228.882 MiB derived (1.001x, within the bar). The Series and homogeneous-frame zero-copy peaks were 0.027 MiB and
  0.035 MiB against a zero-byte derivation; a relative ±15% criterion is undefined, so the operation is not
  measurable under the preregistered bar and remains no-estimate with a named reason. Updated static ceiling:
  **50.7% (38/75)**, below 55% even if every remaining item lands. The final runtime result is recorded below.
- [x] Should dict/multi-column `astype`: **NOT ADOPTED, no estimate for these forms in v4.** Ratios were 1.004
  (two converted dict columns), 1.005 (two-column selection), and 0.336 (dict with a same-dtype target column).
  The formula over-counts a target that does not allocate, so the item failed; single-column `df['c'].astype(...)`
  remains unchanged. Updated static ceiling: **50.7% (38/75)**; the removed forms were not the limiting cells in the
  census. It remains below 55% even if all later items land.
- [x] Should `read_csv(parse_dates=...)`: **NOT ADOPTED, no estimate for this form in v4.** Paired actual peaks
  fell from 994.734 to 587.207 MiB with one parsed date column (-407.527 MiB vs +38.147 MiB derived; -10.683x),
  and from 994.621 to 405.336 MiB with two (-589.285 MiB vs +76.294 MiB derived; -7.724x). Parsing dates removes
  the much larger text result; the additive positive term is contradicted. The then-current static ceiling was
  50.7% (38/75); see the corrected final upper bound below.
- [x] Easy win `numpy.zeros`: **NOT ADOPTED, no estimate in v4.** Three OS peaks were 0.031 MiB versus derived
  expected peaks of 152.588 / 114.441 / 114.441 MiB (ratios 0.00020 / 0.00027 / 0.00027). The array remains virtual
  until written; the cell alone has no measurable incremental peak, so the estimate failed. Updated static ceiling:
  **49.3% (37/75)**, below the unchanged 55% target.
- [x] Easy win `numpy.empty`: **NOT ADOPTED, no estimate in v4.** Three OS peaks were 0.031 MiB against derived
  allocations of 244.141 / 244.141 / 183.105 MiB (ratios 0.00013 / 0.00013 / 0.00017); the pages remain virtual until
  written. Named no-estimate. Updated static ceiling: **49.3% (37/75)**.
- [x] Easy win `numpy.linspace`: **NOT ADOPTED, no estimate in v4.** Ratios were 1.0002 (40M float64), 3.0003
  (60M float32), and 1.0003 (30M float64). The float32 variant exceeded ±15%; it has three live arrays rather than
  the derived single output allocation. Updated static ceiling: **48.0% (36/75)**, below the unchanged 55% target.
- [x] Easy win `numpy.array`: **ADOPTED for known numeric ndarray inputs with `copy=True`** under amendment 5.
  Three fresh copy variants measured/derived at 1.00009 (float64), 1.00012 (float32 conversion), and 1.00019
  (int32 conversion), all within ±15%. Literal/unknown iterables and `copy=False` stay no-estimate. Static ceiling
  remains **48.0% (36/75)** because the notebook census's one `numpy.array` call is not a known-array copy form.
- [x] Easy win `sample`: **NOT ADOPTED, no estimate in v4.** Fresh 15M-row variants measured/derived at 3.006
  (10% without replacement), 2.065 (50% without replacement), and 2.064 (all rows with replacement). Random index
  selection adds workspace not represented by selected data bytes. Updated static ceiling: **46.7% (35/75)**.
- [x] Easy win `describe`: **NOT ADOPTED, no estimate in v4.** Two numeric columns measured 358.164 MiB against
  228.882 MiB derived (1.565x, outside ±15%); one numeric plus one str measured 358.109 / 343.323 MiB (1.043x);
  the two-str variant was censored at a 229.965 MiB bound against 457.764 MiB derived. Both a bar miss and a
  dtype-specific unmeasurable variant fail the item. The corrected final adopted-model static upper bound is
  **28.0% (21/75)**, below the unchanged 55% target (`phase8/coverage_ceiling.md`).

- [x] Runtime dev coverage (five `real_notebooks/` notebooks, Tier 2 harness, local dev datasets): **14/75 = 18.7%**
  of cells with at least one detected operation had every operation estimated; there were no analysis errors. All 75
  operation-bearing cells were analyzed. Notebook1 and notebook4 used `--max-failures 20` to reach later cells after
  consecutive execution errors (7 and 15 cell errors respectively); notebook1's import cell raised
  `ModuleNotFoundError`, and notebook4 contains the source syntax error `df15.head()m`. The other notebooks had 1, 1,
  and 0 cell errors. The dev coverage criterion is **FAILED** under amendment 3(b); the 55% target is unchanged.
  The adopted-model static upper bound is **21/75 = 28.0%**. For headless/local inputs, notebook4's inline display
  magic was disabled, Colab uploads were mapped to the pinned local CSVs, and notebook5's KaggleHub loader call was
  preserved while its adapter read the pinned local CSV; no network access was used. Runtime logs are in ignored
  `benchmarks/results/phase8-dev-runtime/`.

### Information-only probe ratios (no generic bound adopted)

For each failed/deferred frame-referencing form below, the ratio is stored measured peak divided by the referenced
frame/Series payload bytes, using the probe's known row counts and dtypes; no probe was rerun for this calculation.
String probes whose exact `memory_usage(deep=True)` was not stored are not used to increase a numeric-frame maximum.
Censored measurements are bounds, not point ratios.

| Failed/deferred form | Worst measured peak / input bytes | Stored evidence |
|---|---:|---|
| `value_counts` | **3.95x** (362.0 / 91.55 MiB; 12M int64 Series) | [value_counts probe](./benchmarks/phase8/probes/p8_value_counts_diag.out) |
| `duplicated` | **4.02x** (429.82 / 106.81 MiB; 7M-row, two-int64 frame); dense-int variant 1.76x | [second derivation probe](./benchmarks/phase8/probes/p8_duplicated_b2.out) |
| `copy` on `head` / `tail` receivers | **up to 1.25x** using the stored 8-byte/column payload denominator; `tail` on a numeric frame was 1.00x | [copy receiver probes](./benchmarks/phase8/probes/p8_copy_receivers.out), [measurement fixes](./benchmarks/phase8/probes/p8_copy_receivers_fix.out) |
| `reset_index` | **1.002x** (122.293 / 122.070 MiB; RangeIndex, `drop=False`) | [reset-index probe](./benchmarks/phase8/probes/p8_reset_index.out) |
| `Series.map` | **12.99x** (2,478.11 / 190.74 MiB; 25M int64 Series, NumPy ufunc); dict mapper 2.13x | [map probe](./benchmarks/phase8/probes/p8_map.out) |
| `to_numpy` | **1.001x** (229.004 / 228.882 MiB; mixed numeric frame); zero-copy variants were about 0.0002x | [to_numpy probe](./benchmarks/phase8/probes/p8_to_numpy.out) |
| dict / multi-column `astype` | **0.335x** (92.047 / 274.658 MiB; 12M-row, three-numeric-column frame) | [astype probe](./benchmarks/phase8/probes/p8_astype_multi.out) |
| `sample` | **2.064x** (472.344 / 228.882 MiB; 15M-row, two-numeric-column frame) | [sample probe](./benchmarks/phase8/probes/p8_sample.out) |
| `describe` | **1.565x** (358.164 / 228.882 MiB; 15M-row, two-numeric-column frame) | [describe probe](./benchmarks/phase8/probes/p8_describe.out) |
| `read_csv(parse_dates=...)` | N/A: the operation reads a file, not a referenced frame | [parse-dates probe](./benchmarks/phase8/probes/p8_read_csv_dates.out) |
| `numpy.zeros`, `numpy.empty`, `numpy.linspace` | N/A: no referenced input frame; observed allocations do not establish an input-frame multiplier | [zeros](./benchmarks/phase8/probes/p8_numpy_zeros.out), [empty](./benchmarks/phase8/probes/p8_numpy_empty.out), [linspace](./benchmarks/phase8/probes/p8_numpy_linspace.out) |
| Python-function `apply` / `map`, `to_csv`, `join`, `get_dummies`, `corr`; `copy` on an unmodelled receiver | N/A: deliberately deferred or no stored isolated peak/input pair | Deferred-operation policy and `copy` receiver findings above |

**Worst across the measured frame-referencing variants: 12.99x (`Series.map` with a NumPy ufunc).** This is information
only, not a safe bound: observed ratios range from near zero for zero-copy conversions to nearly 13x for one
data-dependent mapper, with hash-table operations also varying by key distribution. A generic `k × input bytes`
fallback does not look stable or defensible and is **not adopted**. The measured `sort_values(...).copy()` peak is for
the whole chain, and the unmodelled `dropna().copy()` regression has no stored isolated input/peak pair; neither is
misreported as an operation-specific ratio.

### Phase 8c status

The amendment-7 fallback is intentionally visible and conservative: a cooperative Tier 1 statistics deadline records
the flag and reason, returns the same operation's Tier 0 estimate (including Tier 0 high under policy B), and computes
risk from that estimate. The firing remains a failure of item T and counts as not estimated in all coverage metrics.
Timeouts outside the cooperative Tier 1 path retain the interceptor's fail-safe behavior. Partial cells display only
`at least X (covers k of n operations)`, without a full-cell upper bound; risk remains UNKNOWN unless the covered part
itself proves WARN or HIGH_RISK. The new multicell split is metadata-only: 32 held-out configurations / 64 cells across
16 templates, including seven templates designed to produce partial cells; no inputs have been generated and it has
not been run.

### Phase 8d freeze verification

- [x] Preserve v1-v3 manifests and generate the v4 manifest with full SHA-256 hashes for all 50 frozen files: 15 changed,
  4 added, 31 unchanged from v3. Document the frozen scope, v4 dev limitations, deferred-operation reasons, and the
  stored idle fallback shares (1M: 11/39; 3M: 9/21; 10M: 24/24).
- [x] Centralize the current freeze target in `benchmarks.frozen.FROZEN_TAG`; update current held-out entry points to use
  that target while retaining explicit historical tags for old multicell groups.
- [x] Add per-operation Tier 1 hard-deadline fallback shares to the val-v5 validation report and update the runbook:
  pilot first, same output folder for full/resume, no recalibration between.
- [x] `ruff check .` passed; changed Python files passed `ruff format --check`.
- [x] Full pytest on mains: 903 passed, 2 tag-dependent freeze tests skipped before the v4 tag exists.
- [x] Fresh GitHub clone checked out `models-frozen-v4` with v1-v4 tags present: guard reported 50 frozen files and
  `problems: []`; `tests/test_timecal.py` and `tests/test_realworld_harness.py` passed (27 passed, 0 skipped).
- [x] Annotated `models-frozen-v4` on commit `dceab6d1a545f7fc2c3e98e87b2cdbd2a1c40f0b`; the guard from the tag
  reported 50 files and `problems: []`. The tag was not moved.
- [x] Push `v4-dev` and `models-frozen-v4` to `origin`. This final PROGRESS-only record is outside the frozen file set.

## Phase 9 — Documentation and release preparation

- [x] Write the release README, architecture guide, model-writing tutorial, evidence-first evaluation, project summary,
  changelog, and contribution guide. Mark DEV, HELD-OUT, FAILED, and INCONCLUSIVE outcomes and link evaluation claims
  to benchmark reports.
- [x] Add a synthetic headless notebook demonstrating safe and risky cells, drivers, an opt-in re-estimated
  suggestion, a partial-cell lower bound, and predicted-versus-measured results. Run it from a clean environment
  against the built wheel; notebook outputs remain cleared.
- [x] Set package metadata and runtime version to 0.4.0, include calibration JSON resources in distributions, and
  build both sdist and wheel. Install the wheel into a clean virtual environment and verify the demo end to end.
- [x] Validation: `pytest -q` passed (915 tests); `ruff check .` passed; changed-file formatting checks passed.
  Repository-wide `ruff format --check .` still reports eight untouched legacy files, including frozen model files.
- [x] Run `python -m benchmarks.frozen check`: 50 files checked, `problems: []`.

### Decisions and remaining work

- The Phase 8 v4 report explicitly lists six censored cells and four `deletes_v4` cells killed before measurement.
  It does not label those kills as execution errors; the evaluation documentation preserves this distinction.
- No TestPyPI/PyPI upload was made. TestPyPI installation commands are in the changelog.
- The fresh Phase 8b notebook set, `val-v5`, and `test-v2` remain unopened and unrun. The Phase 8b collection-owner
  fields still need completion before that future evaluation.

### Phase 9 follow-up: cwd-independent demo and Tier 1 hook check

- [x] Move the synthetic fixtures into the installed `nexus.demo_support` module and keep
  `examples/demo_support.py` as a compatibility import. The notebook no longer changes or depends on its working
  directory; run it from the repository root, `examples/`, and an external temporary directory.
- [x] Make the `select_columns` opt-in explicit in the notebook and README, including the Phase 5b held-out
  over-prediction (46-59% predicted versus 13-19% measured). State that the risk headroom is simulated and the
  predicted-versus-measured comparison is one example, not validation.
- [x] Document the limitation for same-cell intermediate frames. No frozen model file was changed.
- [x] Investigate a 5M-row DataFrame already bound in the kernel: the live hook detected `drop_duplicates` and
  produced a Tier 1 estimate for synthetic numeric frames with 1, 4, and 8 columns. The exact user-reported frame
  could not be reproduced from row count alone; shape and dtype may affect the 250 ms budget.
- [x] Validation: `pytest -q` passed (915 tests), `ruff check .` passed, changed demo files passed formatting, and
  the headless notebook passed from all three working directories. Final freeze guard is run after this update.

## Reliability, optimization integration and end-to-end demo (`feature/nexus-ui`)

No frozen file changed (`python -m benchmarks.frozen check`: 50 files, `problems: []`). All fixes are in the session,
display, trigger and AI layers; the estimates and risk classes are unchanged.

- [x] Audit, confirmed causes. (A) `%%time` cells *are* analysed (same estimate as without the magic); the perceived
  failure was that OK and UNKNOWN verdicts printed nothing in non-verbose mode, so an analysed cell looked
  unanalysed. A hard-deadline timeout also left the cell silent and unestimated. (A/D) Detected-but-uncovered
  operations carried no reason: the pipeline logs a model's `NoEstimateError` only at debug level. (C) Any cell,
  including `os.environ[...] = ...`, replaced `last_source`, so `%nexus optimize` could optimize the configuration
  cell. (C) `chat()` sent no `options`. With Ollama's default context window, a 27.8k-char prompt took 143 s and
  returned an invalid response (empty code); per-operation metadata (driver strings, full-precision floats) was 19k
  of a 25k prompt. (E) FAILED records were created `invalidated=True`, so `lifecycle_status()` always said STALE.
  (E) The validator parsed the raw `%%time` source and lost the cell's inputs: a candidate reassigning an input was
  accepted (old status NO_ESTIMATED_IMPROVEMENT, eligible). (E) `required_outputs` was never passed.
- [x] Fixes. The new `nexus.coverage` module gives each operation a status (estimated, deferred, no_model, declined
  with the model's own reason, or unknown_input), plus a reason when time is unavailable. Verdicts are shown in
  non-verbose mode for UNKNOWN (`%nexus trigger unknown off` hides them) and for triggered opportunities. A hard
  deadline retries once at Tier 0 (labelled), otherwise shows UNKNOWN. Warm-up at load. The optimization target is
  now the last analysed cell with a known operation, re-analysed against the live namespace at optimize time.
  Requests are bounded (`num_predict`, a `num_ctx` sized to the prompt, temperature 0.1), and the request size is
  checked against the context (`NEXUS_OLLAMA_MAX_TOKENS`, `NEXUS_OLLAMA_NUM_CTX`). Prompt metadata is compacted
  (24-line cell: 27.8k to 17.3k chars). The prompt strips magics, lists the validator's own deny lists and names the
  assigned variables. A dropped variable is reported as an advisory warning, not a block: the existing tests treat
  dropping an intermediate as a valid optimization. Error messages are actionable (timeout, missing model). The
  measured wall time and post-cell RSS are added to the history.
- [x] Pre-execution optimization (`nexus.triggers`). An opportunity is surfaced before execution on HIGH_RISK, WARN,
  rejected statistics, or a RAM or time threshold (`%nexus trigger ...`). It never calls the LLM by itself. `%%nexus`
  analyses a cell without running it. `%nexus candidate` and `%nexus approve [insert]` were added. Approve only prints
  by default, because under "Run All" an inserted cell may be executed.
- [x] Finding (frozen, needs approval to change). For a many-to-many merge, Tier 1 computes about 3.6e9 output rows,
  but `guard.py` rejects it as "far outside Tier 0's range" and keeps the Tier 0 prior (55 MB), so the risk class is
  OK. NEXUS now shows the contradiction and triggers an opportunity. The guard and the risk class are unchanged.
- [x] Demo: `notebooks/NEXUS_End_to_End_Demo.ipynb` (58 cells) runs top to bottom in a fresh kernel (nbclient, 74 s,
  0 errors, real Qwen 2.5 Coder 7B call). WARN and HIGH_RISK are labelled simulations (real estimates, simulated
  headroom). Benchmark at 1.1M rows, measured in spawned processes: 2 of 4 peaks inside the range (sort, groupby;
  drop_duplicates and the left merge were over-predicted, measured 0.58x and 0.45x of expected); 4 of 4 time buckets
  matched. This is one machine and one size, information only.
- [x] Live Ollama. Small cell: llama3.2:3b 38.8 s cold, qwen2.5-coder:7b 87 s cold. Warm A/B with an identical prompt:
  options made no consistent difference (24.6/31.3 s vs 31.4/29.5 s). 24-line cell with the compact prompt: valid
  candidate in 211 s with about 1 GB free RAM, so the 120 s default is too short for large cells with a 7B model on
  this machine (documented; the default was not raised).
- [x] Tests: 1027 passed, 1 skipped, 2 pre-existing failures (`test_bench_evaluate::test_end_to_end_report_from_csv`,
  `test_dryrun::test_a_memory_hog_is_killed_at_the_cap`; both also fail on the baseline, 1003 passed). There are 24
  new regression tests in `tests/test_reliability.py`. `test_slow_analysis_times_out_silently` became
  `..._and_says_unknown` (intentional behaviour change). `ruff check .`: only 3 findings remain, in the untracked WIP
  `tests/test_ui_views.py`.
- Open: the guard/fan-out decision (frozen); `*.ipynb` is git-ignored, so the demo needs `git add -f`; semantic
  equivalence of AI candidates remains unverified by design.

### Demo readiness Phase 2: required outputs and in-sample evaluation

- [x] Fix: `%nexus optimize` now passes required outputs to `validate_candidate`. Before, it passed none, so a Qwen
  candidate that dropped `per_store_qty` was STATIC_CHECKS_PASSED and eligible. `ai_context.classify_outputs` marks a
  name as required when a later cell in the input history reads it, when its final value is never read inside the
  cell, or when the cell's trailing expression displays it. Other names are intermediates (`tmp`, `work`), and
  candidates may drop them (an advisory warning is shown). A missing required output gives MISSING_REQUIRED_OUTPUT,
  which is not eligible for approval or insertion. The lifecycle states are unchanged. 9 tests were added in
  `tests/test_required_outputs.py`. In the live demo run, Qwen again omitted `per_store_qty` and the candidate was
  blocked.
- [x] Evaluation: a prediction-only rerun of the dev-v5 measurements on mains power
  (`benchmarks/results/dev-v5-repredict-p2`, 646 of 646 predictions ok, commit 634ce46). Run
  `python -m benchmarks.phase2_accuracy <dir> --out docs/benchmarks/phase2-accuracy --candidates`. All results are
  IN-SAMPLE. The time figures are training-fit figures: 323 of the 360 dev-v5 points are byte-identical to
  `phase6-dev-mains`, the time calibration's fit data.
- [x] Tests: 1036 passed, 1 skipped, and the same 2 failures as the baseline (matplotlib is missing, and the
  dry-run memory-hog test fails). The frozen-file check reports no problems.
- Open: held-out val-v5 and test-v2 have not been run. Risk labels use simulated limits. The candidate metrics come
  from 24 stored Phase 7 candidates. A required output that is also read later in the same cell, with no later cell
  run yet, is still treated as an intermediate.

### Demo readiness Phase 3: final regression and demo verification

- [x] UNKNOWN_COVERAGE candidates are now blocking. Static checks pass, but the resource comparison is incomplete, so
  neither `%nexus approve` nor `%nexus approve insert` accepts them, and `%nexus candidate` says why. 4 tests were
  added, covering both approval commands, the same-cell-plus-downstream `work` case, and legitimate `work` removal.
  Trade-off on the 24 stored Phase 7 candidates: false acceptance goes from 25% to 0%, but false rejection goes from
  0% to 40% (8 of 20 equivalent candidates have incomplete coverage).
- [x] Tests: 1040 passed, 1 skipped, and the 2 known failures. In 1 of 2 full runs,
  `test_controller::test_the_pipeline_uses_the_controller_and_records_the_decision` also failed. It passed 3 of 3
  times in isolation and in the second full run; it depends on free RAM and the time budget, and its code (frozen) was
  not changed. `ruff check .` is clean and the freeze check reports no problems.
- [x] Demo: copies of the notebook ran in a fresh kernel with no errors for both models (Qwen 2.5 Coder 7B: 103 s;
  Llama 3.2 3B: 49 s). Qwen's candidate dropped `per_store_qty` and was blocked as MISSING_REQUIRED_OUTPUT. Llama's
  candidate was STATIC_CHECKS_PASSED and READY. `%nexus approve insert` was checked over the kernel protocol: it gives
  one `set_next_input` payload with `replace: false`, the code is not executed, and a stale candidate gives no payload.
  The visual JupyterLab click-through still has to be done by hand. The repository notebook was left clean (no
  outputs, no execution counts, sources identical to HEAD).
