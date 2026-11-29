"""Tests for Phase 1 native Jupyter monitoring & risk-intelligence UI."""

from __future__ import annotations
from nexus.models.base import Estimate
from nexus.risk import classify

from unittest.mock import patch

import pandas as pd
import pytest
from IPython.core.interactiveshell import InteractiveShell
from traitlets.config import Config

from nexus.extension import get_session
from nexus.pipeline import Pipeline
from nexus.risk import RiskClass, RiskReport, assess
from nexus.ui import (
    NexusView,
    render_dashboard_html,
    render_risk_html,
    risk_label,
)


@pytest.fixture
def shell():
    cfg = Config()
    cfg.HistoryManager.enabled = False
    InteractiveShell.clear_instance()
    ip = InteractiveShell.instance(config=cfg)
    ip.run_line_magic("load_ext", "nexus")
    yield ip
    ip.run_line_magic("unload_ext", "nexus")
    InteractiveShell.clear_instance()


def test_risk_labels_use_low_risk_and_never_safe_to_execute() -> None:
    assert risk_label(RiskClass.OK) == "LOW RISK"
    assert "SAFE TO EXECUTE" not in risk_label(RiskClass.OK)
    assert risk_label(RiskClass.WARN) == "REVIEW RECOMMENDED"
    assert "HIGH RISK" in risk_label(RiskClass.HIGH_RISK)
    assert "UNKNOWN" in risk_label(RiskClass.UNKNOWN)


def test_render_risk_html_theme_variables_and_predicted_vs_live_distinction() -> None:
    df = pd.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})
    report = Pipeline(tier=1).run("out = df.copy()", {"df": df})
    risk = assess(report)
    assert risk is not None

    html_out = render_risk_html(risk, report, include_ops=True)
    assert "--jp-layout-color1" in html_out
    assert "prefers-color-scheme: dark" in html_out
    assert "Predicted Peak RAM" in html_out
    assert "Live Available RAM" in html_out
    assert "Live Kernel RSS" in html_out
    assert "Predicted Time" in html_out
    assert "Analysis Overhead (Actual)" in html_out
    assert "LOW RISK" in html_out
    assert "Detected operations (1)" in html_out


def test_render_unknown_and_html_escaping() -> None:
    risk = RiskReport(
        risk=RiskClass.UNKNOWN,
        reason="<script>alert(1)</script> uncovered",
        headroom=1024 * 1024 * 1024,
    )
    html_out = render_risk_html(risk)
    assert "UNKNOWN — INSUFFICIENT INFORMATION" in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
    assert "<script>alert(1)</script>" not in html_out


def test_dashboard_and_ui_magics_in_interactive_shell(shell, capsys) -> None:
    session = get_session(shell)
    assert session is not None

    shell.user_ns["df"] = pd.DataFrame({"a": [1, 1, 2]})
    shell.run_cell("df.drop_duplicates()")
    capsys.readouterr()

    assert len(session.history) == 1
    assert session.history[0].risk_label == "LOW RISK"

    shell.run_cell("%nexus dashboard")
    out = capsys.readouterr().out
    assert "drop_duplicates" in out

    view = session.dashboard()
    assert isinstance(view, NexusView)
    assert "Session execution history (1 cell(s))" in view._repr_html_()
    assert "drop_duplicates" in repr(view)

    shell.run_cell("%nexus ui off")
    assert session.rich_ui is False
    assert "rich UI off" in capsys.readouterr().out
    shell.run_cell("%nexus ui on")
    assert session.rich_ui is True

    # Fail-safe fallback when IPython.display.display raises
    with patch("IPython.display.display", side_effect=RuntimeError("display failed")):
        shell.run_cell("%nexus dashboard")
    assert "drop_duplicates" in capsys.readouterr().out


def test_empty_dashboard_renders_unknown_verdict() -> None:
    html_out = render_dashboard_html(None, None)
    assert "UNKNOWN — INSUFFICIENT INFORMATION" in html_out


def test_uncertainty_pills_partial_coverage_and_rss_fallback() -> None:
    df = pd.DataFrame({"a": [1, 1, 2], "b": ["x", "x", "y"]})
    # drop_duplicates() without subset triggers Tier 0 fallback (reduced accuracy, conf=0.50)
    report = Pipeline(tier=1).run("out = df.drop_duplicates()", {"df": df})
    risk = assess(report)
    assert risk is not None

    html_out = render_risk_html(risk, report)
    assert "LOW RISK" in html_out
    assert "REDUCED ACCURACY" in html_out
    assert "LOW CONFIDENCE (0.50)" in html_out
    assert "not a guarantee of successful execution" in html_out
    # Live Kernel RSS should fall back to psutil even if report.resources.rss is None
    assert "Live Kernel RSS</div><div class=\"nexus-value\">n/a</div>" not in html_out

    # Partial coverage case
    partial_risk = RiskReport(
        risk=RiskClass.UNKNOWN,
        reason="partial",
        headroom=1024 * 1024 * 1024,
        ram_low=1024,
        ram_expected=2048,
        ram_high=4096,
        confidence=0.45,
        partial=True,
        covered_operations=1,
        total_operations=2,
    )
    partial_html = render_risk_html(partial_risk)
    assert "PARTIAL COVERAGE" in partial_html
    assert "LOW CONFIDENCE (0.45)" in partial_html
    assert "1/2 ops (partial)" in partial_html
def test_high_risk_warning_renders_when_expected_ram_exceeds_headroom():
    MB = 2**20

    estimate = Estimate(
        ram_low=110 * MB,
        ram_expected=120 * MB,
        ram_high=150 * MB,
        time_low=0.1,
        time_expected=0.5,
        time_high=1.0,
        confidence=0.9,
        tier=1,
        drivers=["hash table"],
    )

    risk = classify(
        [estimate],
        headroom=100 * MB,
    )

    assert risk.risk is RiskClass.HIGH_RISK

    html_out = render_risk_html(risk)

    assert "HIGH RISK" in html_out
    assert "120.0 MB" in html_out
    assert "100.0 MB" in html_out
    assert "hash table" in html_out