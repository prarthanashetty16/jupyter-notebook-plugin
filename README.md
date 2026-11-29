# NEXUS

NEXUS is an IPython extension that predicts peak RAM and wall time **before** a Jupyter cell runs. It combines the cell's
syntax with the live kernel's object shapes, dtypes, sizes, and available resources, then applies tiered operation models
to produce ranges, confidence, risk, and optional rule-based suggestions. Unknown operations stay unestimated rather than
receiving a guess.

## Quick start

From a checkout, install the package:

```bash
pip install -e .
```

In a Jupyter notebook:

```python
%load_ext nexus
%nexus verbose on
```

Then create a frame and run a supported operation:

```python
import pandas as pd

frame = pd.DataFrame({"key": [1, 1, 2], "value": [10, 10, 20]})
frame.drop_duplicates()
```

Before that cell executes, verbose mode displays the detected operation, inspected object details, RAM low/expected/high,
an order-of-magnitude time bucket, confidence, cost drivers, and the risk classification. By default, NEXUS shows a card
for WARN, HIGH_RISK and UNKNOWN verdicts (so silence means "predicted to fit", never "not analysed"; hide UNKNOWN with
`%nexus trigger unknown off`) and for any cell that triggers an optimization opportunity. Suggestions can be requested
with `%nexus suggestions`; they are proposals, are re-estimated, and are never applied or executed automatically.
`%nexus help` lists every command.

## Windows setup, Ollama and the end-to-end demo

PowerShell, from the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]" jupyterlab
python -m ipykernel install --user --name nexus-env --display-name "Python (NEXUS)"
jupyter lab notebooks\NEXUS_End_to_End_Demo.ipynb      # select the "Python (NEXUS)" kernel
```

In any notebook: `%load_ext nexus`. Every cell is then analysed before it runs. Start a cell with `%%nexus` to analyse it
**without running it** (the pre-execution check for a cell you suspect is expensive).

**Proactive optimization.** A cell whose prediction is HIGH_RISK or WARN, whose data statistics contradict its estimate,
or that exceeds a threshold you set (`%nexus trigger ram 2GB`, `%nexus trigger time 30s`) shows an *optimization
opportunity* before execution. NEXUS does not contact the LLM by itself; `%nexus optimize` does, for the last analysed
cell with a known operation (a configuration cell such as `os.environ[...] = ...` is never the target).

**Ollama (optional).** Install Ollama, pull a model, then configure NEXUS (environment variables, read at each
`%nexus optimize`):

```powershell
ollama pull qwen2.5-coder:7b        # or llama3.2:3b (faster), llama3.1:8b-instruct-q4_0
$env:NEXUS_OLLAMA_ENABLED = "true"
$env:NEXUS_OLLAMA_MODEL   = "qwen2.5-coder:7b"
$env:NEXUS_OLLAMA_TIMEOUT = "180"     # seconds per request (default 120); the first request also loads the model
python -m nexus.ai_diagnostics        # server, model and generation check
```

| Variable | Default | Meaning |
|---|---|---|
| `NEXUS_OLLAMA_ENABLED` | `false` | AI optimization on/off |
| `NEXUS_OLLAMA_HOST` | `http://localhost:11434` | Ollama server |
| `NEXUS_OLLAMA_MODEL` | (none) | any installed model; nothing is hard-coded |
| `NEXUS_OLLAMA_TIMEOUT` | `120` | request timeout in seconds |
| `NEXUS_OLLAMA_MAX_TOKENS` | `1024` | cap on generated tokens |
| `NEXUS_OLLAMA_NUM_CTX` | `8192` | largest context window requested; prompts that do not fit are refused before sending |

The candidate is validated statically (syntax, forbidden imports and calls, input preservation) and re-estimated; it is
**never executed**. `%nexus candidate` shows its lifecycle state (READY / FAILED / STALE; running any cell makes it
STALE) and `%nexus approve` prints an eligible candidate (`%nexus approve insert` also places it in a new cell below).

**Troubleshooting.**
- *No card appears:* the cell has no known operation, or it is predicted to fit (`%nexus verbose on` shows every
  analysis; `%nexus status` shows whether NEXUS is on).
- *`UNKNOWN ... no estimate`:* the card names, per operation, whether it is deferred, has no model, was declined, or uses
  an input whose shape is unknown before execution.
- *Ollama timeout:* retry once the model is loaded (first request), use a smaller model, or raise `NEXUS_OLLAMA_TIMEOUT`.
- *`exceeds the limit ... NEXUS_OLLAMA_NUM_CTX`:* split the cell, or raise `NEXUS_OLLAMA_NUM_CTX` if the model and RAM
  allow it.
- *`model_not_found`:* `ollama pull <model>` or fix `NEXUS_OLLAMA_MODEL`.
- *Wrong kernel:* in the notebook, `import sys; sys.executable` must point to `.venv\Scripts\python.exe`.

## Supported environment

| Requirement | Support |
|---|---|
| Python | Python >= 3.11. Python 3.10 is unsupported. |
| pandas | pandas >= 3.1. Model derivations and the reported evaluations used pandas 3.1.1; other versions have not been independently validated. |
| Operating system | Windows and Linux. macOS peak-memory measurement is unsupported. |
| NumPy | Installed as a dependency; the reference environment used NumPy 2.5.5. |
| IPython | IPython 8 or later. Load NEXUS in an IPython/Jupyter kernel. |

## Supported operations

“Validated” means that the listed form has a passing derivation probe; it does not mean every input shape, dtype, machine,
or workload has been validated. “Partial” means the model deliberately accepts only a scoped subset. The analyzer can
recognize operations that still have no model.

| Operation | Status | Scope / limitation |
|---|---|---|
| `DataFrame.drop_duplicates` | Validated | Estimates depend on key cardinality and nulls; Tier 1 statistics are bounded. |
| `DataFrame.dropna` | Validated | Supported forms are limited to derived arguments and known frames. |
| `Series.dropna` | Validated | Supported forms are limited to derived arguments and known Series. |
| `DataFrame.merge` | Partial | Limited supported arguments and frame state; RAM warning false alarms remain a known risk-engine failure. |
| `pandas.merge` | Partial | Limited supported arguments and frame state; RAM warning false alarms remain a known risk-engine failure. |
| `DataFrame.groupby` | Partial | Cost depends on key cardinality and aggregation; some per-operation ranges miss the calibration target. |
| `DataFrame.sort_values` | Partial | Time-range coverage is below its development target. |
| `pandas.concat` | Partial | Some dtype/category paths are modeled; concatenating the same frame twice is refused. |
| `pandas.read_csv` | Partial | Local files and understood arguments only. pandas can choose a CPU-dependent serial or parallel reader path. |
| `DataFrame.astype` | Partial | Single-column forms; dict and multi-column forms have no estimate. |
| `Series.astype` | Partial | Single-column forms; dict and multi-column forms have no estimate. |
| `DataFrame.copy` | Partial | Supported receiver forms only; `head()` / `tail()` copies and unknown receivers are refused. |
| `Series.copy` | Partial | Supported receiver forms only; unknown receivers are refused. |
| `DataFrame.fillna` | Partial | Supported scalar/dict values and dtypes only; unsupported extension and Arrow-backed cases are refused. |
| `Series.fillna` | Partial | Supported scalar/dict values and dtypes only; unsupported extension and Arrow-backed cases are refused. |
| `DataFrame.set_index` | Partial | One literal numeric key column; text keys, multiple keys, and several options are refused. |
| `Series.apply` | Partial | Only a supported unary NumPy ufunc on a known Series/column; Python functions have no estimate. |
| `DataFrame.apply` | No estimate | Python-function and other forms are unsupported. |
| `numpy.sort` | Partial | A known ndarray; time evidence is limited. |
| `ndarray @ ndarray` | Partial | Known array shapes/dtypes; time remains machine-dependent. |
| `numpy.array` | Partial | Known numeric ndarray input with `copy=True`; literals, unknown iterables, and `copy=False` are refused. |
| `value_counts` | No estimate | Explicitly deferred in frozen v4. |
| `duplicated` | No estimate | The measured dense-key case contradicted the derivation. |
| `map` | No estimate | `Series.map` forms failed the derivation bar. |
| `explode` | No estimate | Explicitly deferred in frozen v4. |
| `sample` | No estimate | Random-index workspace contradicted the proposed derivation. |
| `describe` | No estimate | Numeric workspace contradicted the proposed derivation. |
| `reset_index` | No estimate | The attempt was invalid; the operation remains deferred. |
| `to_numpy` | No estimate | Zero-copy cases did not provide a measurable incremental peak. |
| `to_csv` | No estimate | Explicitly deferred in frozen v4. |
| `join` | No estimate | Explicitly deferred in frozen v4. |
| `get_dummies` | No estimate | Explicitly deferred in frozen v4. |
| `corr` | No estimate | Explicitly deferred in frozen v4. |
| `numpy.zeros` | No estimate | Lazy pages did not produce a measurable incremental peak. |
| `numpy.empty` | No estimate | Lazy pages did not produce a measurable incremental peak. |
| `numpy.linspace` | No estimate | The float32 probe contradicted the single-output-buffer derivation. |
| Other recognized pandas/NumPy operations | No estimate | Detection is not an estimate; unsupported or unknown code is never guessed. |

The v4 evaluation found runtime coverage of **14/75 operation-bearing development cells (18.7%)**, below the preregistered
55% target (**FAILED**). The optimistic static ceiling was 21/75 (28.0%). See [docs/EVALUATION.md](docs/EVALUATION.md)
and the detailed [known limitations](#known-limitations).

## How it works

```mermaid
flowchart LR
    A[IPython pre_run_cell interceptor] --> B[AST analyzer]
    B --> C[State inspector<br/>shapes, dtypes, bytes, resources]
    C --> D[Tier 0<br/>closed-form models]
    C --> E[Tier 1<br/>bounded statistics]
    C --> F[Tier 2<br/>opt-in safe sandbox]
    D --> G[Cell peak model]
    E --> G
    F --> G
    G --> H[Risk engine<br/>OK / WARN / HIGH_RISK / UNKNOWN]
    H --> I[Rule-based suggestions<br/>re-estimated, user decides]
    I --> J[Notebook output]
    H --> K[Evaluation harness logger<br/>local benchmark records only]
```

Tier 0 uses closed-form cost models. Tier 1 adds bounded, read-only statistics from the live kernel and falls back to
Tier 0 when statistics are unavailable or rejected. Tier 2 is opt-in and may dry-run only operations accepted by its
side-effect safety gate. The cell model accounts for retained outputs and statement order. A partial cell is shown as
“at least X” for the covered operations and has no upper bound for the full cell. Time is shown in order-of-magnitude
buckets, not as a falsely precise point value.

The IPython hook has a short analysis budget and is fail-safe: analysis failures must not prevent the user's cell from
running. Suggestions are never applied automatically. The evaluation harness can write local benchmark records; the
extension itself does not write per-cell JSONL records.

## Privacy

Analysis runs in the local kernel; NEXUS does not send cell code, notebook data, or estimates to a server. Tier 1 derives
a deterministic sampling seed from the cell source using SHA-256 in memory. The extension does not persist the raw cell
source or this seed. The separate benchmark harness records hashes and numeric metadata, not notebook code or data
values.

## Known limitations

- **Coverage FAILED:** 14/75 = 18.7% runtime coverage on the Phase 8 development notebooks, below the 55% preregistered
  target. Static matching is only an optimistic ceiling (21/75 = 28.0%), not runtime coverage.
- **Determinism FAILED:** Tier 1 hard-deadline firings exceeded the preregistered limits both under contention and idle.
  At 10M rows, the idle information-only rerun fell back on all 24/24 attempts; Tier 1 commonly falls back to Tier 0 on
  large cells (around and above 3M rows on the reference laptop). If the outer 250 ms analysis deadline itself expires,
  the hook retries once at Tier 0 (labelled on the card) and otherwise reports the cell as UNKNOWN; it never delays
  execution beyond the two budgets. `%nexus status` reports deadline firings.
- **Fan-out joins:** for many-to-many merges the frozen sanity guard can reject correct Tier 1 statistics (e.g. ~4e8
  output rows) and keep a far lower Tier 0 prior, so the risk class can read OK. NEXUS shows the contradiction and
  surfaces an optimization opportunity, but the estimate itself is unchanged until the frozen guard is revisited.
- **Partial cells:** the displayed lower bound covers only estimated operations; no upper bound is available for the
  complete cell.
- **Same-cell intermediates:** frames created earlier within the cell are not live kernel variables at pre-execution
  time. Their shape or state may be unknown, so operations on those intermediate frames can remain unestimated; this
  differs from operations on an existing frame already bound in the kernel.
- **`read_csv` depends on CPU and pandas internals:** a local read can take different serial or parallel paths based on
  the CPU/worker count. `parse_dates` has no estimate.
- **Narrow empirical base:** one Windows laptop and mostly synthetic benchmark inputs. pandas 3.1.1 is the only pandas
  version used for model derivations and reported evaluation.
- **Risk R2 FAILED:** policy-B ranges exceeded the per-operation false-alarm bar for merge (58.8%) and read_csv (78.0%)
  in the Phase 5 re-evaluation. Risk v2 narrows WARN handling for those operations but does not erase the registered
  failure.
- **Suggestions:** this rule is disabled by default; its saving estimate was optimistic in held-out testing (predicted
  46-59%, measured 13-19%). The [demo notebook](examples/demo.ipynb) explicitly opts it in with
  `suggest(..., enable={"select_columns"})`; that call does not change the default. Suggestions must be reviewed for
  semantics and are not guarantees of savings. See the [Phase 5b report](docs/benchmarks/phase5-suggestions-heldout/suggestions_heldout.md).
- **Held-out evidence is mixed:** Phase 7 multicell v2 and v3 groups FAILED; Phase 8a real-notebook accuracy was
  INCONCLUSIVE. The fresh Phase 8b notebook batch, val-v5, and test-v2 have no results in this release documentation.

See [docs/EVALUATION.md](docs/EVALUATION.md) for phase-by-phase evidence and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
for implementation details.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check .
ruff format --check .
```

## License

MIT; see [LICENSE](LICENSE).
