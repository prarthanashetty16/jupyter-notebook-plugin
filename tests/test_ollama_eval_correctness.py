"""Tests for Phase 6C: isolated semantic correctness validation."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import patch

import numpy as np
import pandas as pd

from benchmarks.ollama_eval.correctness import (
    SemanticStatus,
    compare_outputs,
    run_cell_isolated,
    validate_semantic_equivalence,
)
from benchmarks.ollama_eval.dataset import get_workload


def test_compare_outputs_dataframes_series_arrays_and_scalars() -> None:
    df1 = pd.DataFrame({"a": [1, 2], "b": [1.0, np.nan]})
    df2 = pd.DataFrame({"a": [1, 2], "b": [1.0 + 1e-10, np.nan]})
    assert compare_outputs(df1, df2)[0] is True

    # Changed values
    df_val = pd.DataFrame({"a": [1, 99], "b": [1.0, np.nan]})
    assert compare_outputs(df1, df_val)[0] is False

    # Changed column order
    df_col = df1[["b", "a"]]
    assert compare_outputs(df1, df_col)[0] is False

    # Changed dtype
    df_dtype = pd.DataFrame({"a": np.array([1, 2], dtype=np.int32), "b": [1.0, np.nan]})
    assert compare_outputs(df1, df_dtype)[0] is False

    # Changed index
    df_idx = df1.copy()
    df_idx.index = [10, 20]
    assert compare_outputs(df1, df_idx)[0] is False

    # NumPy arrays & float tolerance
    a1 = np.array([1.0, 2.0, np.nan], dtype=np.float64)
    a2 = np.array([1.0, 2.0 + 1e-10, np.nan], dtype=np.float64)
    assert compare_outputs(a1, a2)[0] is True
    assert compare_outputs(a1, np.array([1.0, 3.0, np.nan], dtype=np.float64))[0] is False

    # Unsupported custom type
    class CustomObj:
        pass

    assert compare_outputs(CustomObj(), CustomObj())[0] is None


def test_isolated_equivalent_and_mismatched_transformations() -> None:
    spec = get_workload("ol_drop_duplicates")
    res_eq = validate_semantic_equivalence(
        spec.workload_id,
        spec.source,
        "result = df.drop_duplicates(subset=['k', 's0'])",
        size="small",
        seed=spec.default_seed,
    )
    assert res_eq.status == SemanticStatus.SEMANTICALLY_EQUIVALENT

    res_mis = validate_semantic_equivalence(
        spec.workload_id,
        spec.source,
        "result = df.drop_duplicates(subset=['k', 's0'], keep='last')",
        size="small",
        seed=spec.default_seed,
    )
    assert res_mis.status == SemanticStatus.SEMANTIC_MISMATCH


def test_isolated_exceptions_and_unsafe_code() -> None:
    spec = get_workload("ol_numpy_sort")
    res_err = validate_semantic_equivalence(
        spec.workload_id,
        spec.source,
        "raise ValueError('bad candidate')",
        size="small",
        seed=spec.default_seed,
    )
    assert res_err.status == SemanticStatus.EXECUTION_ERROR

    res_unsafe = validate_semantic_equivalence(
        spec.workload_id,
        spec.source,
        "import os\nresult = np.sort(arr)",
        size="small",
        seed=spec.default_seed,
    )
    assert res_unsafe.status == SemanticStatus.EXECUTION_ERROR


def test_isolated_timeout_handling() -> None:
    spec = get_workload("ol_numpy_sort")
    res_to = validate_semantic_equivalence(
        spec.workload_id,
        spec.source,
        "while True:\n    pass",
        size="small",
        seed=spec.default_seed,
        timeout_s=0.5,
    )
    assert res_to.status == SemanticStatus.TIMEOUT


def test_isolation_unavailable_fails_closed() -> None:
    with patch(
        "benchmarks.ollama_eval.correctness.check_isolation_available",
        return_value=(False, "mocked isolation failure"),
    ):
        res = validate_semantic_equivalence(
            "ol_numpy_sort", "result = np.sort(arr)", "result = np.sort(arr)"
        )
    assert res.status == SemanticStatus.ISOLATION_UNAVAILABLE


def test_malformed_worker_payload_handled() -> None:
    fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"", stderr=b"")
    with patch("subprocess.run", return_value=fake_proc):
        res = run_cell_isolated("ol_numpy_sort", "result = np.sort(arr)")
    assert res.ok is False
    assert res.exc_type == "SubprocessError"

    # Also test invalid JSON in result.json
    with patch("pathlib.Path.exists", return_value=True), patch(
        "pathlib.Path.read_text", return_value="{bad-json"
    ), patch("subprocess.run", return_value=fake_proc):
        res2 = run_cell_isolated("ol_numpy_sort", "result = np.sort(arr)")
    assert res2.ok is False
    assert res2.exc_type == "MalformedPayloadError"
    assert json.loads("{}") == {}
