"""Tests for nexus.ai_validate: syntax, safety, NEXUS analysis, and resource comparison."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from nexus.ai_validate import ValidationStatus, validate_candidate
from nexus.pipeline import Pipeline
from nexus.risk import assess


def _analyze(source: str, ns: dict[str, object]):
    pipe = Pipeline(tier=1)
    report = pipe.run(source, ns)
    risk = assess(report)
    return pipe, report, risk


def test_syntax_error_rejected_without_execution() -> None:
    df = pd.DataFrame({"a": [1, 2, 3]})
    ns = {"df": df}
    pipe, report, risk = _analyze("out = df.copy()", ns)

    res = validate_candidate(
        "def broken(:\n    pass",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res.status == ValidationStatus.REJECTED
    assert res.syntax_ok is False
    assert "SyntaxError" in (res.syntax_error or "")


@pytest.mark.parametrize(
    "unsafe_code",
    [
        "exec('x = 1')",
        "eval('1 + 1')",
        "import subprocess\nsubprocess.run(['ls'])",
        "import os\nos.system('echo hi')",
        "open('secret.txt', 'w').write('x')",
        "import requests\nrequests.get('http://example.com')",
        "from urllib.request import urlopen\nurlopen('http://example.com')",
        "__import__('os').system('whoami')",
        "import pickle\npickle.loads(b'')",
    ],
)
def test_unsafe_operations_rejected(unsafe_code: str) -> None:
    df = pd.DataFrame({"a": [1, 2, 3]})
    ns = {"df": df}
    pipe, report, risk = _analyze("out = df.copy()", ns)

    res = validate_candidate(
        unsafe_code,
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res.status == ValidationStatus.REJECTED
    assert res.syntax_ok is True
    assert res.safety.safe is False
    assert res.safety.violations


def test_lower_estimated_ram_passes_static_checks() -> None:
    df = pd.DataFrame(
        {"a": np.arange(5000, dtype=np.int64), "b": np.arange(5000, dtype=np.float64)}
    )
    ns = {"df": df}
    orig_src = "tmp = df.copy()\nout = tmp.sort_values('a')"
    pipe, report, risk = _analyze(orig_src, ns)

    alt_src = "out = df.sort_values('a')"
    res = validate_candidate(
        alt_src,
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res.status == ValidationStatus.STATIC_CHECKS_PASSED
    assert res.comparison is not None
    assert res.comparison.comparison_complete is True
    assert (res.comparison.ram_savings_bytes or 0) > 0
    assert (res.comparison.ram_savings_pct or 0.0) > 0.0


def test_higher_estimated_ram_reports_no_estimated_improvement() -> None:
    df = pd.DataFrame({"a": np.arange(5000, dtype=np.int64)})
    ns = {"df": df}
    orig_src = "out = df.sort_values('a')"
    pipe, report, risk = _analyze(orig_src, ns)

    alt_src = "tmp = df.copy()\nout = tmp.sort_values('a')"
    res = validate_candidate(
        alt_src,
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res.status == ValidationStatus.NO_ESTIMATED_IMPROVEMENT
    assert res.comparison is not None
    assert res.comparison.comparison_complete is True
    assert (res.comparison.ram_savings_bytes or 0) < 0


def test_equal_estimated_cost_reports_no_estimated_improvement() -> None:
    df = pd.DataFrame({"a": np.arange(1000, dtype=np.int64)})
    ns = {"df": df}
    orig_src = "out = df.sort_values('a')"
    pipe, report, risk = _analyze(orig_src, ns)

    res = validate_candidate(
        "out = df.sort_values('a')",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res.status == ValidationStatus.NO_ESTIMATED_IMPROVEMENT


def test_unsupported_and_partial_cells_report_unknown_coverage() -> None:
    df = pd.DataFrame({"a": np.arange(1000, dtype=np.int64)})
    ns = {"df": df}
    pipe, report, risk = _analyze("out = df.sort_values('a')", ns)

    # Completely unknown operation
    res_unknown = validate_candidate(
        "out = sorted([3, 1, 2])",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res_unknown.status == ValidationStatus.UNKNOWN_COVERAGE
    assert res_unknown.comparison is not None
    assert res_unknown.comparison.comparison_complete is False

    # Partially recognized cell (sort_values supported, apply/unknown or unmodeled op unsupported)
    # Using a variable not in namespace yields an uncovered detected op.
    res_partial = validate_candidate(
        "out = df.sort_values('a')\nother = unknown_df.copy()",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res_partial.status == ValidationStatus.UNKNOWN_COVERAGE
    assert res_partial.comparison is not None
    assert res_partial.comparison.comparison_complete is False
    assert "copy" in res_partial.comparison.alternative.unsupported_ops


def test_tier2_pipeline_does_not_execute_candidate() -> None:
    df = pd.DataFrame({"a": np.arange(100, dtype=np.int64)})
    ns = {"df": df}
    pipe = Pipeline(tier=2)
    report = pipe.run("out = df.copy()", ns)
    risk = assess(report)

    res = validate_candidate(
        "out = df.sort_values('a')",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
    )
    assert res.syntax_ok is True
    assert res.safety.safe is True
    assert res.candidate_report is not None


def test_input_data_replacement_and_reassignment_rejected() -> None:
    df = pd.DataFrame({"f0": [1.0, 2.0, 3.0], "i0": [1, 2, 3]})
    arr = np.arange(100, dtype=np.float64)
    ns = {"pd": pd, "np": np, "df": df, "arr": arr}

    pipe, report, risk = _analyze("tmp = df.copy()\nresult = tmp.sort_values('f0')", ns)
    res_toy_df = validate_candidate(
        "df = pd.DataFrame({'f0': [1.0, 2.0]})\nresult = df.sort_values('f0')",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
        required_outputs=("result",),
    )
    assert res_toy_df.status == ValidationStatus.INPUT_DATA_REPLACEMENT
    assert res_toy_df.input_preservation.ok is False

    res_del = validate_candidate(
        "result = df.sort_values('f0')\ndel df",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
        required_outputs=("result",),
    )
    assert res_del.status == ValidationStatus.INPUT_REASSIGNMENT

    res_missing_out = validate_candidate(
        "out = df.sort_values('f0')",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
        required_outputs=("result",),
    )
    assert res_missing_out.status == ValidationStatus.MISSING_REQUIRED_OUTPUT

    # Derived rebinding of df (reading df on RHS) is allowed conservatively
    res_derived = validate_candidate(
        "df = df.sort_values('f0')\nresult = df",
        original_report=report,
        original_risk=risk,
        namespace=ns,
        pipeline=pipe,
        required_outputs=("result",),
    )
    assert res_derived.input_preservation.ok is True

    pipe2, report2, risk2 = _analyze("result = np.sort(arr.copy())", ns)
    res_toy_arr = validate_candidate(
        "arr = np.array([1, 2, 3, 4, 5])\nresult = np.sort(arr)",
        original_report=report2,
        original_risk=risk2,
        namespace=ns,
        pipeline=pipe2,
        required_outputs=("result",),
    )
    assert res_toy_arr.status == ValidationStatus.INPUT_DATA_REPLACEMENT


_SCOPE_NS = {"pd": pd, "df": pd.DataFrame({"f0": [1.0, 2.0, 3.0]})}


def _validate_scope(candidate: str):
    pipe, report, risk = _analyze("tmp = df.copy()\nresult = tmp.sort_values('f0')", _SCOPE_NS)
    return validate_candidate(
        candidate,
        original_report=report,
        original_risk=risk,
        namespace=_SCOPE_NS,
        pipeline=pipe,
        required_outputs=("result",),
    )


@pytest.mark.parametrize(
    "candidate",
    [
        "def f():\n    result = df.sort_values('f0')\n    return result\nout = f()",
        "async def f():\n    result = df.sort_values('f0')",
        "class K:\n    result = df.sort_values('f0')",
        "def f():\n    global result\n    result = df.sort_values('f0')\nf()",
        "g = lambda: (result := df.sort_values('f0'))",
        "out = [result for result in [df.sort_values('f0')]]",
        "out = {result: 1 for result in ['f0']}",
    ],
    ids=[
        "function",
        "async-function",
        "class",
        "global-in-function",
        "lambda",
        "listcomp",
        "dictcomp",
    ],
)
def test_bindings_outside_the_notebook_scope_do_not_satisfy_a_required_output(
    candidate: str,
) -> None:
    res = _validate_scope(candidate)
    assert res.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "result" in " ".join(res.input_preservation.reasons)


@pytest.mark.parametrize(
    "candidate",
    [
        "if len(df) > 0:\n    result = df.sort_values('f0')\nelse:\n    result = df",
        "for col in ['f0']:\n    result = df.sort_values(col)",
        "while True:\n    result = df.sort_values('f0')\n    break",
        "try:\n    result = df.sort_values('f0')\nexcept KeyError:\n    result = df",
        "result, n = df.sort_values('f0'), 3",
        "(result, *rest) = [df.sort_values('f0'), 1]",
        "result = other = df.sort_values('f0')",
        "if (result := df.sort_values('f0')) is not None:\n    pass",
        "out = [(result := df.sort_values(c)) for c in ['f0']]",
        "match 1:\n    case _:\n        result = df.sort_values('f0')",
    ],
    ids=[
        "if",
        "for",
        "while",
        "try",
        "tuple",
        "starred",
        "chained",
        "walrus",
        "walrus-in-comprehension",
        "match",
    ],
)
def test_notebook_scope_bindings_satisfy_a_required_output(candidate: str) -> None:
    res = _validate_scope(candidate)
    assert res.status != ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert res.input_preservation.ok, res.input_preservation.reasons


@pytest.mark.parametrize(
    "candidate",
    [
        "result = df.sort_values('f0')\ndel result",
        "result = df.sort_values('f0')\nn = 3\ndel n, result",
        "result = df.sort_values('f0')\nn = 3\ndel (n, result)",
        "result = df.sort_values('f0')\ndel [result]",
        "result = df.sort_values('f0')\nif len(df) > 0:\n    del result",
        "result = df.sort_values('f0')\nfor col in ['f0']:\n    del result\n    result = df",
        "result = df.sort_values('f0')\ntry:\n    del result\nexcept NameError:\n    pass",
        "result = df.sort_values('f0')\ndel result\nif len(df) > 0:\n    result = df",
        "result = df.sort_values('f0')\ndef f():\n    global result\n    del result",
        "result = df.sort_values('f0')\ndef f():\n    global result\n    del result\nresult = df",
    ],
    ids=[
        "assign-then-del",
        "tuple-del",
        "parenthesized-tuple-del",
        "list-del",
        "del-in-if",
        "del-and-rebind-in-loop",
        "del-in-try",
        "conditional-rebind-after-del",
        "global-del-in-function",
        "global-del-in-function-then-rebind",
    ],
)
def test_deleted_required_output_is_not_produced(candidate: str) -> None:
    res = _validate_scope(candidate)
    assert res.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "result" in " ".join(res.input_preservation.reasons)


@pytest.mark.parametrize(
    "candidate",
    [
        "result = df.sort_values('f0')\ndel result\nresult = df.sort_values('f0')",
        "result = df.sort_values('f0'); del result; result = df.sort_values('f0')",
        "result = df.sort_values('f0')\ndef f():\n    result = 1\n    del result",
        "result = df.sort_values('f0')\ndel result['f0']",
        "tmp = df.copy()\nresult = tmp.sort_values('f0')\ndel tmp",
    ],
    ids=[
        "rebind-after-del",
        "rebind-after-del-same-line",
        "function-local-del",
        "subscript-del",
        "del-of-an-intermediate",
    ],
)
def test_required_output_that_survives_deletions_is_produced(candidate: str) -> None:
    res = _validate_scope(candidate)
    assert res.status != ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert res.input_preservation.ok, res.input_preservation.reasons
