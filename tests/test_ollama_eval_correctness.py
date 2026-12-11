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
    with (
        patch("pathlib.Path.exists", return_value=True),
        patch("pathlib.Path.read_text", return_value="{bad-json"),
        patch("subprocess.run", return_value=fake_proc),
    ):
        res2 = run_cell_isolated("ol_numpy_sort", "result = np.sort(arr)")
    assert res2.ok is False
    assert res2.exc_type == "MalformedPayloadError"
    assert json.loads("{}") == {}


def test_phase6_failure_regressions() -> None:
    # 1. drop_duplicates: invented pd.option_context('optimize', True)
    s1 = get_workload("ol_drop_duplicates")
    r1 = validate_semantic_equivalence(
        s1.workload_id,
        s1.source,
        "with pd.option_context('optimize', True):\n    result = df.drop_duplicates(subset=['k', 's0'])",
        size="small",
        seed=s1.default_seed,
    )
    assert r1.status == SemanticStatus.EXECUTION_ERROR

    # 2. groupby: reset_index(drop=True) + 4 column names
    s2 = get_workload("ol_groupby")
    r2 = validate_semantic_equivalence(
        s2.workload_id,
        s2.source,
        "result = df.groupby('c0', observed=False)['f0'].agg(['mean', 'sum', 'count']).reset_index(drop=True)\nresult.columns = ['c0', 'f0_mean', 'f0_sum', 'f0_count']",
        size="small",
        seed=s2.default_seed,
    )
    assert r2.status == SemanticStatus.EXECUTION_ERROR

    # 3. copy: malformed trailing quote
    s3 = get_workload("ol_copy")
    r3 = validate_semantic_equivalence(
        s3.workload_id,
        s3.source,
        "result = df[['k', 'f0']].dropna()\"",
        size="small",
        seed=s3.default_seed,
    )
    assert r3.status == SemanticStatus.EXECUTION_ERROR

    # 4. fillna_dropna: scalar .fillna() inside apply
    s4 = get_workload("ol_fillna_dropna")
    r4 = validate_semantic_equivalence(
        s4.workload_id,
        s4.source,
        "df = df.dropna(subset=['f0']).copy()\ndef f(row):\n    row['f1'] = row['f1'].fillna(0.0)\n    return row\nresult = df.apply(f, axis=1)",
        size="small",
        seed=s4.default_seed,
    )
    assert r4.status == SemanticStatus.EXECUTION_ERROR

    # 5. value_counts: del undefined tmp
    s5 = get_workload("ol_value_counts")
    r5 = validate_semantic_equivalence(
        s5.workload_id,
        s5.source,
        "result = df['s0'].value_counts(dropna=False)\ndel df, tmp",
        size="small",
        seed=s5.default_seed,
    )
    assert r5.status == SemanticStatus.EXECUTION_ERROR

    # 6. sort_values: 3-row toy DataFrame replacement
    s6 = get_workload("ol_sort_values")
    r6 = validate_semantic_equivalence(
        s6.workload_id,
        s6.source,
        "df = pd.DataFrame({'f0': [1., 2., 3.], 'i0': [4, 5, 6]})\nresult = df.sort_values(['f0', 'i0'], ascending=[True, False])",
        size="small",
        seed=s6.default_seed,
    )
    assert r6.status == SemanticStatus.SEMANTIC_MISMATCH

    # 7. matmul: 2x2 toy array replacement
    s7 = get_workload("ol_matmul")
    r7 = validate_semantic_equivalence(
        s7.workload_id,
        s7.source,
        "a = np.array([[1, 2], [3, 4]])\nb = np.array([[5, 6], [7, 8]])\nresult = np.matmul(a, b)",
        size="small",
        seed=s7.default_seed,
    )
    assert r7.status == SemanticStatus.SEMANTIC_MISMATCH

    # 8. numpy_sort: 5-element toy array replacement
    s8 = get_workload("ol_numpy_sort")
    r8 = validate_semantic_equivalence(
        s8.workload_id,
        s8.source,
        "arr = np.array([1, 2, 3, 4, 5])\nresult = np.sort(arr)",
        size="small",
        seed=s8.default_seed,
    )
    assert r8.status == SemanticStatus.SEMANTIC_MISMATCH
