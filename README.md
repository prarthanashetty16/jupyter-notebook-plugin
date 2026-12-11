# NEXUS

NEXUS is an IPython extension that estimates the peak additional RAM and wall-clock time of supported pandas and NumPy operations before a Jupyter cell runs. It displays memory-risk warnings, explains what drives the estimate, and offers alternatives you can review. NEXUS 0.4.0 is alpha research software.

## Why predict before execution?

A notebook kernel can already hold several large objects when a cell starts. Joins can multiply rows, sorts and group-bys can allocate temporary workspaces, and copying or converting a column can briefly keep both representations alive. If the resulting memory pressure exceeds available RAM, the operating system can terminate the kernel and its in-memory state. A process monitor can show current memory use, but that snapshot cannot tell you how large the next operation's temporary allocation will be.

## How estimation works

| Tier | Method | When it is used |
| --- | --- | --- |
| 0 | Operation-specific formulas estimate output buffers, temporary allocations, and work from shapes, dtypes, byte sizes, and known options. Time models use calibrated throughput where available. | Fast baseline and fallback. |
| 1 | Bounded, read-only sampling of live data informs the formulas with statistics such as key cardinality, null frequency, and string lengths. Cell-seeded sampling makes the sample reproducible. | Default. Falls back to Tier 0 if sampling is unavailable, exceeds its deadline, or yields a rejected estimate. |
| 2 | An experimental subprocess runs an eligible operation on reduced inputs and extrapolates sampled measurements. A safety gate limits what the subprocess accepts. Sample representativeness and scaling fit affect the result. | Explicit opt-in via `%nexus tier 2`. The adaptive controller decides when to escalate, and can keep a cheaper estimate. Use with trusted notebook code. |

The cell peak model accounts for statement order, intermediate results, and retained outputs. Available memory and the projected additional peak drive the risk verdict. The report can show low, expected, and high RAM estimates, time buckets, confidence, modeled operations, and cost drivers. A partial estimate is displayed as a lower bound for the modeled work. The full-cell upper bound is unavailable in that case.

## Features and status

- **Implemented.** Automatic pre-execution estimates with HTML or text output, analysis-only preview, memory-risk alerts, coverage explanations, and an in-kernel dashboard. The report uses live variable metadata and identifies relevant inputs and cost drivers. Rules can propose smaller dtypes, more selective CSV reads, or release of unused variables when applicable. Candidates are re-estimated and reviewed by the user.
- **Implemented, optional.** On-demand Ollama optimization sends cell code and a bounded context to the configured endpoint. NEXUS statically validates and re-estimates the candidate. The user can inspect, print, or insert an eligible candidate for manual review.
- **Experimental.** Tier 2 dry-run estimation and its escalation policy.
- **Future work.** Wider model coverage, stronger estimates for large joins, better time transfer across machines, and further independent notebook evaluation. The package has no checkpoint or kernel recovery feature.

## Architecture and execution flow

```mermaid
flowchart LR
    A["IPython pre_run_cell or preview magic"] --> B["AST analysis"]
    C["Live namespace and host headroom"] --> D["Operation registry and tier controller"]
    B --> D
    D --> E["Cell peak, time bucket and coverage"]
    E --> F["Risk, suggestions and notebook output"]
    F --> G["IPython executes a normal cell"]
    G --> H["post_run_cell records time and RSS"]
```

`extension.py` registers the magics and event callbacks. `session.py` manages the analysis budget, display, and history. `analyzer.py` parses the AST, while `state.py` describes live inputs. `pipeline.py`, `registry.py`, and `models/` select and run estimators. `cellpeak.py` and `risk.py` summarize the cell. The analysis budget is 250 ms per attempt by default. On a deadline, a higher-tier analysis can retry once at Tier 0. Normal execution proceeds even if analysis fails. The post-execution hook records wall time and **post-cell RSS** in session history. Benchmark peak measurement uses a separate instrument.

See the [architecture reference](docs/ARCHITECTURE.md) for more detail.

## Technology stack and repository layout

| Component | Purpose |
| --- | --- |
| Python AST and IPython | Static analysis, kernel hooks, and notebook magics |
| pandas and NumPy | Supported operations and live input metadata |
| psutil | Available memory and process RSS |
| setuptools | Wheel, editable install, and calibration commands |
| pytest, Ruff, GitHub Actions | Tests, linting, formatting, and CI |
| matplotlib and scikit-learn | Optional benchmark reporting and learning dependencies |
| JupyterLab or Notebook | Front end for a Python IPython kernel |
| Ollama | Optional model server for user-requested optimization |

```text
src/nexus/       Extension, estimators, calibration data, risk, suggestions, UI
benchmarks/      Synthetic cases, isolated measurements, and evaluation tools
tests/           Unit, integration, instrument, and freeze checks
docs/            Architecture, evaluation protocols, and benchmark evidence
examples/        Core demo notebook and helpers
notebooks/       End-to-end demonstration
real_notebooks/  Notebook and dataset manifest for research evaluation
tools/           Static operation inventory utility
.github/         CI workflow
pyproject.toml   Packaging, dependencies, and tool configuration
```

## Prerequisites

Install Git and Python 3.12 for the commands below and the reference benchmark environment. Package metadata permits Python 3.11 and newer. Runtime dependencies are pandas 3.1+, NumPy 1.23+ subject to dependency resolution, psutil 5.9+, and IPython 8+. The research reference used pandas 3.1.1 and NumPy 2.5.5. Windows and Linux are supported for peak-memory measurement. macOS can use the IPython extension, with limited measurement support. Install JupyterLab or Jupyter Notebook if you want a browser interface.

## Installation

```bash
git clone https://github.com/prarthanashetty16/jupyter-notebook-plugin.git
cd jupyter-notebook-plugin
```

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

macOS or Linux:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
```

In the activated environment:

```bash
python -m pip install -e . jupyterlab
python -m pip check
python -c "from importlib.metadata import version; print(version('nexus'))"
python -m ipykernel install --user --name nexus-env --display-name "Python (NEXUS)"
jupyter lab
```

Create or open a notebook with the **Python (NEXUS)** kernel. Run the following in a notebook cell:

```python
import sys
print(sys.executable)
%load_ext nexus
%nexus status
```

The executable should be under `.venv\Scripts` on Windows or `.venv/bin` on macOS and Linux. The status should show NEXUS on and Tier 1.

## Configuration

No configuration file is required. Settings set with magics apply to the current kernel session. Use `%unload_ext nexus` to detach the hooks, and run `%load_ext nexus` in a new kernel to enable them again.

| Setting | Default | Command |
| --- | --- | --- |
| Automatic analysis | On after loading | `%nexus on` or `%nexus off` |
| Maximum estimation tier | 1 | `%nexus tier 0`, `%nexus tier 1`, or `%nexus tier 2` |
| Display | Alert cards and optimization opportunities | `%nexus verbose on` for all reports, `%nexus ui off` for text |
| Optimization triggers | WARN, HIGH_RISK, and rejected statistics enabled. RAM/time thresholds unset. | `%nexus trigger ram 2GB`, `%nexus trigger time 30s`, `%nexus trigger reset` |
| Unknown verdicts | Shown | `%nexus trigger unknown off` |
| Optional suggestion rules | Per-rule defaults | `%nexus rule enable select_columns`, `%nexus rule disable select_columns` |

Set environment variables before launching Jupyter with `$env:NAME = "value"` in PowerShell or `export NAME=value` on macOS/Linux. `NEXUS_ENABLE_RULES` accepts comma-separated rule names. `NEXUS_MACHINE_PROFILE` overrides the machine profile path produced by `nexus-calibrate-machine`. `NEXUS_CALIBRATION` defaults to the packaged calibration and accepts `local` or an artifact path. Experimental sampling defaults to `NEXUS_DRYRUN_FRACTION=0.10` and `NEXUS_DRYRUN_ROW_CAP=1000000`.

### Optional Ollama setup

Start [Ollama](https://ollama.com/) and run `ollama pull qwen2.5-coder:7b`. Set the first and third variables below in the shell that launches Jupyter, then run `python -m nexus.ai_diagnostics` to check the server and generation.

| Variable | Default |
| --- | --- |
| `NEXUS_OLLAMA_ENABLED` | `false`. Set to `true` to enable optimization. |
| `NEXUS_OLLAMA_HOST` | `http://localhost:11434` |
| `NEXUS_OLLAMA_MODEL` | Unset. Set to an installed model such as `qwen2.5-coder:7b`. |
| `NEXUS_OLLAMA_TIMEOUT` | 120 seconds per request |
| `NEXUS_OLLAMA_MAX_TOKENS` | 1024 |
| `NEXUS_OLLAMA_NUM_CTX` | 8192 |

Normal analysis runs locally. `%nexus optimize` sends the target cell and bounded context to the configured endpoint only when requested. Use `%nexus candidate` to inspect its state and `%nexus approve` to print an eligible candidate. `%nexus approve insert` also requests insertion into a new cell. Review the code and its semantics before running it yourself.

## Use NEXUS in a notebook

After loading the extension, create data in its own cell so the estimator can inspect the live frame:

```python
import pandas as pd

frame = pd.DataFrame({"key": [1, 1, 2] * 100_000, "value": [10, 20, 30] * 100_000})
```

Preview a deduplication in a separate cell:

```python
%%nexus
deduplicated = frame.drop_duplicates(subset=["key"])
```

The preview analyzes the operation without executing the cell body. Compare expected and high RAM against available headroom. **WARN** indicates a memory concern, **HIGH_RISK** indicates a stronger concern, **UNKNOWN** means coverage or resource information is insufficient, and **LOW RISK** is a prediction. Use `%nexus explain` or `%nexus suggestions` to inspect the estimate and alternatives. Review any partial coverage and unsupported operations before proceeding.

Remove `%%nexus` and rerun to execute the original statement. Automatic analysis is advisory and normal cells proceed after the report. Use `%nexus dashboard` for session history, including elapsed time and RSS after analyzed cells run. Try the [core demo](examples/demo.ipynb) or [end-to-end demo](notebooks/NEXUS_End_to_End_Demo.ipynb).

## Supported operations

| Family | Modeled forms |
| --- | --- |
| pandas cleaning and copies | Scoped DataFrame and Series `dropna`, DataFrame `drop_duplicates`, numeric and supported text `fillna`, `copy`, and single-column `astype` |
| pandas joins and grouping | Scoped DataFrame and top-level `merge`, `concat`, and `groupby` with supported aggregations |
| pandas indexing and ordering | `sort_values`, single numeric-key `set_index`, and supported unary NumPy ufuncs through `Series.apply` |
| I/O | Local `pandas.read_csv` with recognized options |
| NumPy | Known-array `numpy.sort`, array matrix multiplication, and supported numeric ndarray copies via `numpy.array` |

Coverage depends on arguments, dtype, and input state. Examples of deferred or unsupported paths include `read_csv(parse_dates=...)`, arbitrary Python functions in `apply`, `value_counts`, `duplicated`, `map`, `explode`, and lazy allocation paths such as `numpy.empty`. Model derivations and scoped refusals are recorded in the [evaluation archive](docs/EVALUATION.md).

## Testing and benchmarking

From the repository root with the virtual environment active:

```bash
python -m pip install -e ".[dev,bench]"
python -m pytest
python -m ruff check .
python -m ruff format --check .
python -m benchmarks small --ops drop_duplicates --max-points 3 --tiers 0,1 --out benchmarks/results/submission-smoke
```

For held-out work, run `python -m benchmarks.frozen check` in a checkout of the applicable frozen tag. The development branch includes the Windows Tier 2 watchdog repair and fails the v4 check by design.

The smoke command limits the run to three development configurations. The benchmark runs cases in isolated processes, measures peak incremental RSS and wall time, and compares measurements with model predictions. Use an unused output path for a fresh run. The suite can resume from an existing results directory. Inspect the generated report and CSVs for prediction errors, interval coverage, misses, skipped cases, and measurement censoring. Small, noisy measurements can be excluded by the evaluation floors. Keep the machine idle and check the recorded environment before comparing runs. See the [evaluation protocol](docs/EVALUATION.md) for full-suite and held-out methodology.

## Limitations and future improvements

- The archived Phase 8 development evaluation estimated 14 of 75 operation-bearing cells (18.7%), below its 55% target. The optimistic static ceiling was 21 of 75 (28.0%). Detection alone gives no estimate.
- Large samples can hit Tier 1 deadlines. A many-to-many merge can have a much larger output than the Tier 0 prior, especially if the Tier 1 sanity guard rejects sampled statistics.
- Dynamic dispatch, unknown receivers, arbitrary functions, and intermediate shapes that cannot be propagated limit pre-execution analysis. Jupyter output retention and other processes can change actual headroom.
- Hardware, OS, library versions, data distribution, and CPU threading affect the measurements. The published evaluations use a narrow reference environment. Earlier false-alarm and held-out accuracy targets remain failed or inconclusive as recorded in the evaluation.
- Tier 2 polls the worker's memory. On Windows it monitors the Python worker directly and also checks the lifetime working-set peak in the completed sample. Polling can allow a transient overshoot. Use Tier 0 or Tier 1 when memory is tight.
- The Windows watchdog fix changes a file covered by `models-frozen-v4`. Published results apply to the tagged stack. The current checkout is ineligible for new v4 held-out measurements, and the freeze check intentionally reports the changed watchdog.
- Suggestions can have optimistic savings estimates and require semantic review. Broader workload validation, better deadline behavior, and per-operation accuracy improvements are open research tasks.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `No module named nexus` | Compare the notebook's `sys.executable` with the environment used for `python -m pip install -e .`. Select the registered kernel and restart it. |
| PowerShell blocks activation | Run the venv interpreter directly, for example `.\.venv\Scripts\python.exe -m pip install -e . jupyterlab`, then use the same interpreter for `-m ipykernel install` and `-m jupyterlab`. |
| The notebook shows no card | Check `%nexus status`, turn on `%nexus verbose on`, or use `%%nexus` for an explicit report. |
| `UNKNOWN` or partial coverage | Read the operation-level reason, move input creation to an earlier cell if needed, and inspect real memory headroom before running. |
| Dependency resolution fails | Use Python 3.12 in a new virtual environment, check access to the package index, then run `python -m pip check`. |
| Ollama timeout or missing model | Run the diagnostics, check the host and installed model name, and allow time for the model to load. |

## Contributing

Fork the repository, clone your fork, make a topic branch, and run the checks above. Open a pull request describing the change, evidence, and remaining limitations. Read the [contribution guide](CONTRIBUTING.md) before changing estimators, frozen files, or evaluation protocols.

## License

NEXUS is distributed under the MIT License. Copyright remains with NEXUS Contributors. See [LICENSE](LICENSE).

## Acknowledgements and references

NEXUS builds on the work of the Jupyter, IPython, pandas, NumPy, and psutil communities. See [Project Jupyter](https://jupyter.org/), [IPython](https://ipython.readthedocs.io/en/stable/), [pandas](https://pandas.pydata.org/docs/), [NumPy](https://numpy.org/doc/stable/), and [psutil](https://psutil.readthedocs.io/en/stable/).
