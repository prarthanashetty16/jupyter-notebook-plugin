"""Phase 6B: Reproducible benchmark dataset and workload suite for Ollama evaluation.

Reuses ``benchmarks.datasets.DatasetConfig`` / ``make_frame`` for deterministic
synthetic pandas DataFrames and NumPy RNG for array workloads. Supports ``small``,
``medium``, and ``large`` size tiers; ``small`` is fast for routine tests, while
``large`` is opt-in and never executed automatically during unit tests.
"""

from __future__ import annotations

import os
import platform
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import psutil

from benchmarks.datasets import DatasetConfig, make_frame
from nexus.ai_context import build_cell_context
from nexus.ai_optimize import CellOptimizer, OptimizationResult
from nexus.ai_validate import CandidateValidationResult, validate_candidate
from nexus.ollama_client import OllamaClient, OllamaConfig
from nexus.pipeline import CellReport, Pipeline
from nexus.risk import RiskReport, assess

PROMPT_VERSION = "phase6-v1"
SIZE_TIERS = ("small", "medium", "large")


@dataclass(frozen=True, kw_only=True)
class WorkloadInputs:
    """Deterministic materialized inputs for one workload run."""

    workload_id: str
    size: str
    seed: int
    namespace: dict[str, Any]
    input_summary: dict[str, Any]
    expected_output_kind: str


@dataclass(frozen=True, kw_only=True)
class WorkloadSpec:
    """Definition of one reproducible benchmark workload."""

    workload_id: str
    name: str
    category: str
    description: str
    objective: str
    source: str
    output_var: str
    default_seed: int
    size_configs: dict[str, dict[str, Any]]
    expected_output_kind: str
    expected_characteristics: str
    memory_characteristics: str
    builder: Callable[[str, int, Path | None], dict[str, Any]]

    def build_inputs(
        self,
        size: str = "small",
        seed: int | None = None,
        work_dir: Path | None = None,
    ) -> WorkloadInputs:
        if size not in SIZE_TIERS:
            raise ValueError(f"size must be one of {SIZE_TIERS}, got {size!r}")
        used_seed = self.default_seed if seed is None else seed
        ns = self.builder(size, used_seed, work_dir)
        summary: dict[str, Any] = {}
        for key, val in ns.items():
            if isinstance(val, pd.DataFrame):
                summary[key] = {
                    "kind": "DataFrame",
                    "shape": list(val.shape),
                    "dtypes": {str(c): str(d) for c, d in val.dtypes.items()},
                    "nbytes": int(val.memory_usage(deep=True).sum()),
                }
            elif isinstance(val, pd.Series):
                summary[key] = {
                    "kind": "Series",
                    "shape": list(val.shape),
                    "dtype": str(val.dtype),
                    "nbytes": int(val.memory_usage(deep=True)),
                }
            elif isinstance(val, np.ndarray):
                summary[key] = {
                    "kind": "ndarray",
                    "shape": list(val.shape),
                    "dtype": str(val.dtype),
                    "nbytes": int(val.nbytes),
                }
            elif isinstance(val, list) and val and all(isinstance(x, pd.DataFrame) for x in val):
                summary[key] = {
                    "kind": "list[DataFrame]",
                    "count": len(val),
                    "shapes": [list(x.shape) for x in val],
                    "nbytes": int(sum(x.memory_usage(deep=True).sum() for x in val)),
                }
            elif isinstance(val, str) and key.endswith("_path"):
                try:
                    nbytes = os.path.getsize(val)
                except OSError:
                    nbytes = 0
                summary[key] = {"kind": "file", "nbytes": int(nbytes)}
        return WorkloadInputs(
            workload_id=self.workload_id,
            size=size,
            seed=used_seed,
            namespace=ns,
            input_summary=summary,
            expected_output_kind=self.expected_output_kind,
        )


def collect_environment_metadata() -> dict[str, Any]:
    """Capture Python, OS, CPU, RAM, pandas, and NumPy environment details."""
    vm = psutil.virtual_memory()
    return {
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "os": platform.system(),
        "os_release": platform.release(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count_logical": os.cpu_count(),
        "total_ram_bytes": int(vm.total),
        "available_ram_bytes": int(vm.available),
        "pandas_version": pd.__version__,
        "numpy_version": np.__version__,
        "platform": sys.platform,
    }


@dataclass(frozen=True, kw_only=True)
class BaselineExecutionRecord:
    """Recorded execution of the original baseline cell (not an AI candidate)."""

    workload_id: str
    size: str
    seed: int
    ok: bool
    source: str
    output_kind: str | None = None
    output_shape: tuple[int, ...] | None = None
    error: str | None = None
    elapsed_s: float = 0.0
    environment: dict[str, Any] | None = None


@dataclass(frozen=True, kw_only=True)
class CandidateGenerationRecord:
    """Recorded Ollama generation and static validation result (candidate NOT executed)."""

    workload_id: str
    size: str
    seed: int
    model: str
    prompt_version: str
    generation_ok: bool
    generation_latency_s: float
    original_report: CellReport
    original_risk: RiskReport | None
    optimization: OptimizationResult
    validation: CandidateValidationResult | None = None


def run_baseline_workload(
    spec: WorkloadSpec,
    *,
    size: str = "small",
    seed: int | None = None,
    work_dir: Path | None = None,
) -> tuple[BaselineExecutionRecord, Any]:
    """Execute the original baseline cell in a clean namespace and capture output."""
    inputs = spec.build_inputs(size=size, seed=seed, work_dir=work_dir)
    ns = dict(inputs.namespace)
    t0 = time.perf_counter()
    try:
        exec(compile(spec.source, f"<{spec.workload_id}>", "exec"), ns)  # noqa: S102
        out = ns.get(spec.output_var)
        shape = tuple(getattr(out, "shape", ())) or None
        rec = BaselineExecutionRecord(
            workload_id=spec.workload_id,
            size=inputs.size,
            seed=inputs.seed,
            ok=True,
            source=spec.source,
            output_kind=type(out).__name__,
            output_shape=shape,
            elapsed_s=time.perf_counter() - t0,
            environment=collect_environment_metadata(),
        )
        return rec, out
    except Exception as exc:
        rec = BaselineExecutionRecord(
            workload_id=spec.workload_id,
            size=inputs.size,
            seed=inputs.seed,
            ok=False,
            source=spec.source,
            error=f"{type(exc).__name__}: {exc}",
            elapsed_s=time.perf_counter() - t0,
            environment=collect_environment_metadata(),
        )
        return rec, None


def generate_candidate_for_workload(
    spec: WorkloadSpec,
    *,
    size: str = "small",
    seed: int | None = None,
    work_dir: Path | None = None,
    client: OllamaClient | None = None,
    pipeline: Pipeline | None = None,
) -> CandidateGenerationRecord:
    """Build NEXUS context, request an AI candidate, and run static validation (never executes candidate)."""
    inputs = spec.build_inputs(size=size, seed=seed, work_dir=work_dir)
    pipe = pipeline if pipeline is not None else Pipeline(tier=1)
    orig_report = pipe.run(spec.source, inputs.namespace)
    orig_risk = assess(orig_report)
    snapshot = build_cell_context(
        orig_report,
        orig_risk,
        source=spec.source,
        cell_seq=1,
        required_outputs=(spec.output_var,),
    )

    used_client = client if client is not None else OllamaClient(OllamaConfig.from_env())
    optimizer = CellOptimizer(used_client)

    t0 = time.perf_counter()
    opt_res = optimizer.optimize(snapshot)
    gen_latency = time.perf_counter() - t0

    validation: CandidateValidationResult | None = None
    if opt_res.ok and opt_res.suggestion is not None:
        validation = validate_candidate(
            opt_res.suggestion.alternative_code,
            original_report=orig_report,
            original_risk=orig_risk,
            namespace=inputs.namespace,
            pipeline=pipe,
            suggestion=opt_res.suggestion,
            required_outputs=(spec.output_var,),
        )

    return CandidateGenerationRecord(
        workload_id=spec.workload_id,
        size=inputs.size,
        seed=inputs.seed,
        model=used_client.config.model,
        prompt_version=PROMPT_VERSION,
        generation_ok=opt_res.ok,
        generation_latency_s=gen_latency,
        original_report=orig_report,
        original_risk=orig_risk,
        optimization=opt_res,
        validation=validation,
    )


# -- Workload builders -------------------------------------------------------------------

_ROW_TIERS = {
    "drop_duplicates": {"small": 4_000, "medium": 60_000, "large": 400_000},
    "merge": {"small": 3_000, "medium": 40_000, "large": 250_000},
    "groupby": {"small": 4_000, "medium": 60_000, "large": 400_000},
    "sort_values": {"small": 4_000, "medium": 60_000, "large": 400_000},
    "read_csv": {"small": 3_000, "medium": 40_000, "large": 250_000},
    "astype": {"small": 4_000, "medium": 60_000, "large": 400_000},
    "concat": {"small": 2_000, "medium": 25_000, "large": 150_000},
    "matmul": {"small": 128, "medium": 512, "large": 1536},
    "numpy_sort": {"small": 20_000, "medium": 500_000, "large": 4_000_000},
    "copy": {"small": 4_000, "medium": 60_000, "large": 400_000},
    "fillna_dropna": {"small": 4_000, "medium": 60_000, "large": 400_000},
    "value_counts": {"small": 4_000, "medium": 60_000, "large": 400_000},
}


def _build_drop_duplicates(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["drop_duplicates"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=2,
            n_float=2,
            n_object=2,
            n_category=1,
            n_datetime=0,
            dup_rate=0.35,
            cardinality=0.2,
            distribution="real_like",
            seed=seed,
        )
    )
    return {"pd": pd, "df": df}


def _build_merge(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["merge"][size]
    left = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=2,
            n_float=1,
            n_object=1,
            n_category=0,
            n_datetime=0,
            cardinality=max(10, n // 4),
            distribution="real_like",
            seed=seed,
        )
    )
    right = make_frame(
        DatasetConfig(
            n_rows=max(100, n // 2),
            n_int=1,
            n_float=2,
            n_object=1,
            n_category=0,
            n_datetime=0,
            cardinality=max(10, n // 4),
            distribution="real_like",
            seed=seed + 1,
        )
    ).drop_duplicates(subset=["k"])
    return {"pd": pd, "left": left, "right": right}


def _build_groupby(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["groupby"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=2,
            n_float=2,
            n_object=1,
            n_category=1,
            n_datetime=0,
            cardinality=0.05,
            null_rate=0.1,
            distribution="real_like",
            seed=seed,
        )
    )
    return {"pd": pd, "df": df}


def _build_sort_values(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["sort_values"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=2,
            n_float=2,
            n_object=1,
            n_category=0,
            n_datetime=0,
            null_rate=0.05,
            distribution="real_like",
            seed=seed,
        )
    )
    return {"pd": pd, "df": df}


def _build_read_csv(size: str, seed: int, work_dir: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["read_csv"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=2,
            n_float=2,
            n_object=2,
            n_category=0,
            n_datetime=0,
            null_rate=0.05,
            distribution="real_like",
            seed=seed,
        )
    )
    base_dir = work_dir if work_dir is not None else Path(tempfile.gettempdir())
    base_dir.mkdir(parents=True, exist_ok=True)
    csv_path = base_dir / f"nexus_ol_read_csv_{size}_{seed}.csv"
    df.to_csv(csv_path, index=False)
    return {"pd": pd, "csv_path": str(csv_path)}


def _build_astype(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["astype"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=2,
            n_float=2,
            n_object=2,
            n_category=0,
            n_datetime=0,
            cardinality=0.02,
            distribution="real_like",
            seed=seed,
        )
    )
    return {"pd": pd, "df": df}


def _build_concat(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["concat"][size]
    frames = [
        make_frame(
            DatasetConfig(
                n_rows=n,
                n_int=2,
                n_float=2,
                n_object=1,
                n_category=0,
                n_datetime=0,
                seed=seed + i,
            )
        )
        for i in range(3)
    ]
    return {"pd": pd, "df1": frames[0], "df2": frames[1], "df3": frames[2]}


def _build_matmul(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    dim = _ROW_TIERS["matmul"][size]
    rng = np.random.default_rng(seed)
    a = rng.standard_normal((dim, dim), dtype=np.float64)
    b = rng.standard_normal((dim, dim), dtype=np.float64)
    return {"np": np, "a": a, "b": b}


def _build_numpy_sort(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["numpy_sort"][size]
    rng = np.random.default_rng(seed)
    arr = rng.standard_normal(n, dtype=np.float64)
    return {"np": np, "arr": arr}


def _build_copy(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["copy"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=2,
            n_float=2,
            n_object=2,
            n_category=1,
            n_datetime=0,
            distribution="real_like",
            seed=seed,
        )
    )
    return {"pd": pd, "df": df}


def _build_fillna_dropna(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["fillna_dropna"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=1,
            n_float=2,
            n_object=2,
            n_category=0,
            n_datetime=0,
            null_rate=0.25,
            null_pattern="clustered",
            seed=seed,
        )
    )
    return {"pd": pd, "df": df}


def _build_value_counts(size: str, seed: int, _wd: Path | None) -> dict[str, Any]:
    n = _ROW_TIERS["value_counts"][size]
    df = make_frame(
        DatasetConfig(
            n_rows=n,
            n_int=1,
            n_float=1,
            n_object=2,
            n_category=0,
            n_datetime=0,
            cardinality=0.1,
            null_rate=0.05,
            distribution="real_like",
            seed=seed,
        )
    )
    return {"pd": pd, "df": df}


WORKLOADS: tuple[WorkloadSpec, ...] = (
    WorkloadSpec(
        workload_id="ol_drop_duplicates",
        name="DataFrame deduplication with redundant copy",
        category="drop_duplicates",
        description="Deduplicates a mixed-dtype DataFrame with 35% duplicate rows after copying.",
        objective="Reduce peak RAM and copy overhead while preserving deduplicated rows.",
        source="tmp = df.copy()\nresult = tmp.drop_duplicates(subset=['k', 's0'])",
        output_var="result",
        default_seed=101,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["drop_duplicates"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="Unique (k, s0) rows preserving first occurrence and original dtypes.",
        memory_characteristics="Copy allocates a full frame before hash-table deduplication.",
        builder=_build_drop_duplicates,
    ),
    WorkloadSpec(
        workload_id="ol_merge",
        name="Inner merge on Zipfian keys with copies",
        category="merge",
        description="Joins two mixed-dtype DataFrames on key 'k' after unnecessary defensive copies.",
        objective="Avoid redundant input copies while preserving exact inner join output.",
        source="l = left.copy()\nr = right.copy()\nresult = pd.merge(l, r, on='k', how='inner')",
        output_var="result",
        default_seed=102,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["merge"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="Inner join DataFrame on 'k' with suffixed overlapping columns.",
        memory_characteristics="Two full input copies plus hash-join index and output allocation.",
        builder=_build_merge,
    ),
    WorkloadSpec(
        workload_id="ol_groupby",
        name="Groupby aggregation on categorical and numeric columns",
        category="groupby",
        description="Groups by low-cardinality category 'c0' and computes mean, sum, count on 'f0'.",
        objective="Preserve exact grouped aggregations while minimizing intermediate overhead.",
        source="tmp = df.copy()\nresult = tmp.groupby('c0', observed=False)['f0'].agg(['mean', 'sum', 'count'])",
        output_var="result",
        default_seed=103,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["groupby"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="Aggregated DataFrame indexed by c0 with columns mean, sum, count.",
        memory_characteristics="Full copy before groupby aggregation.",
        builder=_build_groupby,
    ),
    WorkloadSpec(
        workload_id="ol_sort_values",
        name="Multi-column sort_values with redundant copy",
        category="sort_values",
        description="Sorts mixed-dtype DataFrame by float and int columns after copying.",
        objective="Eliminate redundant copy while preserving exact sort order.",
        source="tmp = df.copy()\nresult = tmp.sort_values(['f0', 'i0'], ascending=[True, False])",
        output_var="result",
        default_seed=104,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["sort_values"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="Sorted DataFrame with original index preserved.",
        memory_characteristics="Full frame copy plus sort permutation and reindexed output.",
        builder=_build_sort_values,
    ),
    WorkloadSpec(
        workload_id="ol_read_csv",
        name="CSV ingestion followed by column projection",
        category="read_csv",
        description="Reads all columns from CSV then projects to 3 columns.",
        objective="Use usecols when projecting columns to reduce CSV parsing memory.",
        source="raw = pd.read_csv(csv_path)\nresult = raw[['k', 'i0', 'f0']]",
        output_var="result",
        default_seed=105,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["read_csv"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="3-column DataFrame ('k', 'i0', 'f0') with default RangeIndex.",
        memory_characteristics="Full CSV parsed into RAM before dropping unused text columns.",
        builder=_build_read_csv,
    ),
    WorkloadSpec(
        workload_id="ol_astype",
        name="Dtype casting pipeline with copy",
        category="astype",
        description="Casts integer column to float64 and low-cardinality string column to category.",
        objective="Avoid unnecessary intermediate copies during dtype conversions.",
        source="out = df.copy()\nout['i0'] = out['i0'].astype('float64')\nout['s0'] = out['s0'].astype('category')\nresult = out",
        output_var="result",
        default_seed=106,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["astype"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="DataFrame with float64 'i0' and category 's0'.",
        memory_characteristics="Deep copy plus per-column cast allocations.",
        builder=_build_astype,
    ),
    WorkloadSpec(
        workload_id="ol_concat",
        name="Concatenation of three copied DataFrames",
        category="concat",
        description="Copies three DataFrames before concatenating them vertically.",
        objective="Avoid pre-concat copies while preserving exact concatenated output.",
        source="result = pd.concat([df1.copy(), df2.copy(), df3.copy()], ignore_index=True)",
        output_var="result",
        default_seed=107,
        size_configs={k: {"n_rows_each": v} for k, v in _ROW_TIERS["concat"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="Concatenated DataFrame with RangeIndex of length 3*n.",
        memory_characteristics="Three extra frame copies alive simultaneously during concat.",
        builder=_build_concat,
    ),
    WorkloadSpec(
        workload_id="ol_matmul",
        name="Dense NumPy matrix multiplication",
        category="matmul",
        description="Copies two float64 matrices before computing matrix product.",
        objective="Avoid redundant matrix copies while preserving float64 product.",
        source="result = a.copy() @ b.copy()",
        output_var="result",
        default_seed=108,
        size_configs={k: {"dim": v} for k, v in _ROW_TIERS["matmul"].items()},
        expected_output_kind="ndarray",
        expected_characteristics="2D float64 ndarray of shape (dim, dim).",
        memory_characteristics="Two redundant matrix copies plus output matrix.",
        builder=_build_matmul,
    ),
    WorkloadSpec(
        workload_id="ol_numpy_sort",
        name="NumPy 1D array sort with extra copy",
        category="numpy.sort",
        description="Copies a float64 array before calling np.sort (which already returns a copy).",
        objective="Remove redundant pre-sort copy while preserving sorted float64 array.",
        source="result = np.sort(arr.copy())",
        output_var="result",
        default_seed=109,
        size_configs={k: {"n_items": v} for k, v in _ROW_TIERS["numpy_sort"].items()},
        expected_output_kind="ndarray",
        expected_characteristics="Sorted 1D float64 ndarray.",
        memory_characteristics="Double allocation from arr.copy() plus np.sort output.",
        builder=_build_numpy_sort,
    ),
    WorkloadSpec(
        workload_id="ol_copy",
        name="Feature engineering with full-frame copy before projection",
        category="copy",
        description="Copies entire DataFrame to compute one derived ratio column, then projects.",
        objective="Avoid copying unused columns before computing derived feature.",
        source="work = df.copy()\nwork['ratio'] = work['f0'] / (work['i0'] + 1.0)\nresult = work[['k', 'ratio']]",
        output_var="result",
        default_seed=110,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["copy"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="2-column DataFrame ('k', 'ratio') with float64 ratio.",
        memory_characteristics="Full multi-dtype copy when only 2 columns are used.",
        builder=_build_copy,
    ),
    WorkloadSpec(
        workload_id="ol_fillna_dropna",
        name="Data-cleaning pipeline with dropna and fillna",
        category="fillna_dropna",
        description="Drops rows missing 'f0', copies, then fills missing values in 'f1'.",
        objective="Avoid redundant copy after dropna while preserving cleaned DataFrame.",
        source="cleaned = df.dropna(subset=['f0']).copy()\ncleaned['f1'] = cleaned['f1'].fillna(0.0)\nresult = cleaned",
        output_var="result",
        default_seed=111,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["fillna_dropna"].items()},
        expected_output_kind="DataFrame",
        expected_characteristics="Filtered DataFrame with no NaNs in 'f0' or 'f1'.",
        memory_characteristics="dropna creates a new frame; explicit .copy() duplicates it.",
        builder=_build_fillna_dropna,
    ),
    WorkloadSpec(
        workload_id="ol_value_counts",
        name="String column value_counts with copy",
        category="value_counts",
        description="Copies DataFrame before computing value_counts on a string column.",
        objective="Avoid full DataFrame copy when counting values of one column.",
        source="tmp = df.copy()\nresult = tmp['s0'].value_counts(dropna=False)",
        output_var="result",
        default_seed=112,
        size_configs={k: {"n_rows": v} for k, v in _ROW_TIERS["value_counts"].items()},
        expected_output_kind="Series",
        expected_characteristics="int64 Series of counts indexed by distinct 's0' values.",
        memory_characteristics="Full DataFrame copy for a single-column frequency count.",
        builder=_build_value_counts,
    ),
)

WORKLOADS_BY_ID: dict[str, WorkloadSpec] = {w.workload_id: w for w in WORKLOADS}


def get_workload(workload_id: str) -> WorkloadSpec:
    """Look up a benchmark workload by ID."""
    if workload_id not in WORKLOADS_BY_ID:
        raise KeyError(f"Unknown workload_id: {workload_id!r}")
    return WORKLOADS_BY_ID[workload_id]
