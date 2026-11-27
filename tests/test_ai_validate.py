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
    df = pd.DataFrame({"a": np.arange(5000, dtype=np.int64), "b": np.arange(5000, dtype=np.float64)})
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
