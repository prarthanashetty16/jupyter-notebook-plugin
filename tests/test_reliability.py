"""Regression tests for the reliability audit (pre-execution analysis, triggers, Ollama, lifecycle).

Each test names the confirmed bug it guards. Ollama is replaced by a fake HTTP response here; the
live checks against a real server are in ``tests/test_ollama_live.py`` (opt-in).
"""

from __future__ import annotations

import json
import urllib.error
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from IPython.core.interactiveshell import InteractiveShell
from traitlets.config import Config

from nexus.ai_context import assigned_outputs, build_cell_context
from nexus.ai_optimize import _build_messages, generation_options, prompt_source
from nexus.ai_validate import ValidationStatus, validate_candidate
from nexus.coverage import CoverageStatus, op_coverage, time_unavailable_reason
from nexus.extension import get_session
from nexus.ollama_client import OllamaConfig, OllamaConfigError
from nexus.pipeline import Pipeline
from nexus.risk import RiskClass, RiskReport
from nexus.session import OptimizationLifecycleStatus
from nexus.triggers import TriggerConfig, evaluate, parse_duration, parse_size


class _FakeResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self._data = json.dumps(payload).encode("utf-8")
        self.status = 200

    def read(self, n: int = -1) -> bytes:
        return self._data if n < 0 else self._data[:n]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _chat(code: str, title: str = "Sort without the copy") -> dict[str, object]:
    body = {
        "title": title,
        "alternative_code": code,
        "rationale": ["The copy is never used."],
        "assumptions": ["tmp is not read later."],
        "tradeoffs": ["none"],
    }
    return {"model": "fake:1b", "message": {"role": "assistant", "content": json.dumps(body)}}


@pytest.fixture
def shell(monkeypatch):
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "true")
    monkeypatch.setenv("NEXUS_OLLAMA_MODEL", "fake:1b")
    cfg = Config()
    cfg.HistoryManager.enabled = False
    InteractiveShell.clear_instance()
    ip = InteractiveShell.instance(config=cfg)
    ip.run_line_magic("load_ext", "nexus")
    ip.run_cell("%nexus ui off")
    ip.user_ns["df"] = pd.DataFrame(
        {"a": np.arange(2000) % 37, "b": np.random.default_rng(0).random(2000)}
    )
    yield ip
    ip.run_line_magic("unload_ext", "nexus")
    InteractiveShell.clear_instance()


# --- A. pre-execution analysis -------------------------------------------------------------


def test_time_cell_magic_is_analysed_like_plain_code(shell):
    session = get_session(shell)
    shell.run_cell("out = df.sort_values('b')")
    plain = [(e.op.name, e.estimate.ram_expected) for e in session.last_report.estimates]
    shell.run_cell("%%time\nout = df.sort_values('b')")
    timed = [(e.op.name, e.estimate.ram_expected) for e in session.last_report.estimates]
    assert plain and plain == timed


def test_unknown_verdict_is_shown_in_non_verbose_mode(shell, capsys):
    """Bug A: an UNKNOWN cell printed nothing, which looked identical to "not analysed"."""
    capsys.readouterr()
    shell.run_cell("s = df.describe()")
    out = capsys.readouterr().out
    assert "UNKNOWN" in out
    assert "describe" in out and "deferred" in out


def test_coverage_names_why_each_operation_has_no_estimate():
    """Bug A/D: partial coverage said only "no estimate"; each op now carries a reason."""
    frame = pd.DataFrame({"k": np.arange(500) % 7, "v": np.arange(500.0)})
    src = (
        "a1 = df.sort_values('v')\n"
        "a2 = df.describe()\n"
        "a3 = df.nunique()\n"
        "a4 = zz.sort_values('q')\n"
    )
    report = Pipeline(tier=1).run(src, {"pd": pd, "df": frame})
    by_line = {c.op.lineno: c for c in op_coverage(report)}
    assert by_line[1].status == CoverageStatus.ESTIMATED
    assert by_line[2].status == CoverageStatus.DEFERRED and by_line[2].reason
    assert by_line[3].status == CoverageStatus.NO_MODEL
    assert by_line[4].status == CoverageStatus.UNKNOWN_INPUT and "zz" in by_line[4].reason


def test_declined_model_reason_is_reported():
    frame = pd.DataFrame({"k": np.arange(100) % 7, "v": np.arange(100.0)})
    report = Pipeline(tier=0).run("m = df.merge(df, on='k')", {"pd": pd, "df": frame})
    (cov,) = op_coverage(report)
    if cov.status != CoverageStatus.ESTIMATED:  # the frozen merge model declines a self-merge
        assert cov.status == CoverageStatus.DECLINED and cov.reason


def test_time_unavailable_has_a_reason():
    frame = pd.DataFrame({"v": np.arange(100.0)})
    report = Pipeline(tier=0).run("a = df.sort_values('v')\nb = df.describe()", {"df": frame})
    from nexus.risk import assess

    risk = assess(report)
    assert risk.partial
    assert "not all operations" in time_unavailable_reason(report, risk)


def test_hard_deadline_falls_back_to_tier0_instead_of_silence(shell, capsys, monkeypatch):
    session = get_session(shell)
    calls = {"n": 0}
    real = session._run_pipeline

    def first_times_out(pipeline, source, ns):
        calls["n"] += 1
        return None if calls["n"] == 1 else real(pipeline, source, ns)

    monkeypatch.setattr(session, "_run_pipeline", first_times_out)
    session.verbose = True
    capsys.readouterr()
    shell.run_cell("out = df.sort_values('b')")
    assert session.last_report is not None and session.last_report.estimates
    assert all(e.estimate.tier == 0 for e in session.last_report.estimates)
    assert "Tier 0 estimate shown instead" in capsys.readouterr().out


def test_measured_wall_time_is_attached_to_history(shell):
    session = get_session(shell)
    shell.run_cell("out = df.sort_values('b')")
    entry = session.history[-1]
    assert entry.actual_wall_s is not None and entry.actual_wall_s >= 0
    assert entry.rss_after is None or entry.rss_after > 0


# --- B. proactive pre-execution opportunity ------------------------------------------------


def test_parse_thresholds():
    assert parse_size("500MB") == 500 * 1024**2
    assert parse_size("1.5g") == int(1.5 * 1024**3)
    assert parse_duration("500ms") == 0.5 and parse_duration("2m") == 120.0
    with pytest.raises(ValueError):
        parse_size("lots")


def _risk(level: RiskClass, **kw) -> RiskReport:
    return RiskReport(risk=level, reason="test", ram_low=10, ram_expected=20, ram_high=30, **kw)


class _Report:
    ops = [object()]
    estimates = []


def test_trigger_policy():
    cfg = TriggerConfig()
    assert evaluate(cfg, _Report(), _risk(RiskClass.HIGH_RISK), cell_seq=1, source_hash="h")
    assert evaluate(cfg, _Report(), _risk(RiskClass.WARN), cell_seq=1, source_hash="h")
    assert evaluate(cfg, _Report(), _risk(RiskClass.OK), cell_seq=1, source_hash="h") is None
    off = cfg.updated(["warn", "off"])
    assert evaluate(off, _Report(), _risk(RiskClass.WARN), cell_seq=1, source_hash="h") is None
    ram = cfg.updated(["ram", "15B"])
    opp = evaluate(ram, _Report(), _risk(RiskClass.OK), cell_seq=3, source_hash="h")
    assert opp is not None and opp.cell_seq == 3 and "threshold" in opp.reasons[0]
    # a partial cell triggers only when the covered part's LOWER bound exceeds the threshold
    partial = _risk(RiskClass.UNKNOWN, partial=True)
    assert (
        evaluate(cfg.updated(["ram", "15B"]), _Report(), partial, cell_seq=1, source_hash="h")
        is None
    )
    assert evaluate(cfg.updated(["ram", "5B"]), _Report(), partial, cell_seq=1, source_hash="h")


def test_threshold_surfaces_opportunity_before_execution(shell, capsys):
    session = get_session(shell)
    shell.run_cell("%nexus trigger ram 1KB")
    capsys.readouterr()
    shell.run_cell("out = df.sort_values('b')")
    out = capsys.readouterr().out
    assert "optimization opportunity (before execution)" in out
    assert session.opportunity is not None
    assert session.opportunity.cell_seq == session.target.cell_seq


def test_preview_cell_magic_analyses_without_running(shell, capsys):
    session = get_session(shell)
    capsys.readouterr()
    shell.run_cell("%%nexus\npreviewed = df.sort_values('b')")
    out = capsys.readouterr().out
    assert "previewed" not in shell.user_ns
    assert "NOT executed" in out
    assert session.target is not None and "previewed" in session.target.source


# --- C. Ollama: correct cell, prompt, limits, errors ---------------------------------------


def test_config_cell_never_becomes_the_optimization_target(shell, capsys):
    """Bug C: a model-configuration cell run after the workload was optimized instead of it."""
    shell.run_cell("tmp = df.copy()\nout = tmp.sort_values('b')")
    shell.run_cell("import os\nos.environ['NEXUS_OLLAMA_MODEL'] = 'fake:1b'")
    sent = {}

    def fake(req, timeout=None):
        sent["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResponse(_chat("out = df.sort_values('b')"))

    with patch("urllib.request.urlopen", side_effect=fake):
        shell.run_cell("%nexus optimize")
    user = sent["body"]["messages"][1]["content"]
    assert "tmp.sort_values('b')" in user
    assert "os.environ" not in user
    assert sent["body"]["options"]["num_predict"] > 0
    assert sent["body"]["options"]["num_ctx"] >= 2048
    assert "WARNING: the alternative no longer assigns tmp" in capsys.readouterr().out


def test_prompt_strips_magics_and_lists_forbidden_imports():
    frame = pd.DataFrame({"v": np.arange(10.0)})
    src = "%%time\nout = df.sort_values('v')"
    report = Pipeline(tier=0).run(src, {"df": frame})
    snap = build_cell_context(report, None, source=src, cell_seq=1)
    user = _build_messages(snap)[1]["content"]
    assert "%%time" not in user.split("<untrusted_cell_source>")[1]
    assert "magics" in user and "subprocess" in user
    # ``out`` is the cell's result, never offered to the model as a removable intermediate
    assert "you may remove them" not in user
    assert snap.source == src  # the snapshot keeps the original text and hash
    assert prompt_source("x = 1") == ("x = 1", False)


def test_generation_options_fit_the_prompt():
    cfg = OllamaConfig(enabled=True, model="m", max_tokens=512, num_ctx=4096)
    small = generation_options(1000, cfg)
    assert small["num_predict"] == 512 and 2048 <= small["num_ctx"] <= 4096
    assert generation_options(10**6, cfg)["num_ctx"] == 4096


def test_generation_limits_from_env():
    cfg = OllamaConfig.from_env(
        {
            "NEXUS_OLLAMA_MAX_TOKENS": "256",
            "NEXUS_OLLAMA_NUM_CTX": "4096",
            "NEXUS_OLLAMA_MODEL": "m",
        }
    )
    assert (cfg.max_tokens, cfg.num_ctx) == (256, 4096)
    with pytest.raises(OllamaConfigError):
        OllamaConfig.from_env({"NEXUS_OLLAMA_MAX_TOKENS": "-1"})


def test_timeout_error_is_actionable_and_lifecycle_is_failed(shell, capsys):
    shell.run_cell("out = df.sort_values('b')")
    session = get_session(shell)
    with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
        shell.run_cell("%nexus optimize")
    out = capsys.readouterr().out
    assert "timeout" in out and "NEXUS_OLLAMA_TIMEOUT" in out and "fake:1b" in out
    record = session.last_optimization
    assert record.status == OptimizationLifecycleStatus.FAILED
    assert (
        record.lifecycle_status(
            current_source=session.target.source,
            current_cell_seq=session.target.cell_seq,
            current_snapshot_id=session.last_snapshot_id,
        )
        == OptimizationLifecycleStatus.FAILED
    )  # was reported as STALE before the fix
    assert "FAILED" in session.optimization_status()
    assert "approval refused" in session.approve()


def test_unavailable_server_and_missing_model(shell, capsys):
    shell.run_cell("out = df.sort_values('b')")
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
        shell.run_cell("%nexus optimize")
    assert "connection" in capsys.readouterr().out
    err = urllib.error.HTTPError("u", 404, "not found", {}, None)
    with patch("urllib.request.urlopen", side_effect=err):
        shell.run_cell("%nexus optimize")
    assert "ollama pull fake:1b" in capsys.readouterr().out


# --- E. validation and lifecycle -----------------------------------------------------------


def test_unsafe_candidate_is_rejected_and_not_approvable(shell, capsys):
    shell.run_cell("out = df.sort_values('b')")
    session = get_session(shell)
    code = "import os\nos.system('echo hi')\nout = df.sort_values('b')"
    with patch("urllib.request.urlopen", return_value=_FakeResponse(_chat(code))):
        shell.run_cell("%nexus optimize")
    out = capsys.readouterr().out
    assert "REJECTED" in out and "disallowed import 'os'" in out
    assert not session.is_last_optimization_eligible_for_approval()
    assert "approval refused" in session.approve()


def test_ready_candidate_is_approved_into_a_new_cell_but_not_run(shell, capsys):
    shell.run_cell("tmp = df.copy()\nout = tmp.sort_values('b')")
    session = get_session(shell)
    code = "approved_marker = 1\nout = df.sort_values('b')"
    with patch("urllib.request.urlopen", return_value=_FakeResponse(_chat(code))):
        shell.run_cell("%nexus optimize")
    assert session.last_optimization.status == OptimizationLifecycleStatus.READY
    inserted = {}
    with patch.object(
        shell, "set_next_input", side_effect=lambda c, replace=False: inserted.update(c=c)
    ):
        shell.run_cell("%nexus approve")
        assert not inserted  # the default only prints the code
        shell.run_cell("%nexus approve insert")
    assert inserted["c"] == code
    assert "approved_marker = 1" in capsys.readouterr().out
    assert "approved_marker" not in shell.user_ns  # approval never executes


def test_candidate_goes_stale_when_any_cell_runs(shell, capsys):
    shell.run_cell("out = df.sort_values('b')")
    session = get_session(shell)
    with patch(
        "urllib.request.urlopen", return_value=_FakeResponse(_chat("out = df.sort_values('b')"))
    ):
        shell.run_cell("%nexus optimize")
    assert session.is_last_optimization_eligible_for_approval()
    shell.run_cell("df['c'] = 1")  # the context changed: the candidate was built for other data
    assert not session.is_last_optimization_eligible_for_approval()
    assert "STALE" in session.optimization_status()
    assert "approval refused" in session.approve()


def test_validator_handles_time_magic_in_original(shell):
    """Bug: the validator parsed the raw ``%%time`` source, so input-preservation checks lost
    the cell's inputs (SyntaxError) and could not see a reassigned input."""
    shell.user_ns["scale"] = 2.0  # read by the cell, but not an inspected frame
    shell.run_cell("%%time\nout = df.sort_values('b')['b'] * scale")
    session = get_session(shell)
    result = validate_candidate(
        "scale = 3.0\nout = df.sort_values('b')['b'] * scale",
        original_report=session.last_report,
        original_risk=session.last_risk,
        namespace=shell.user_ns,
    )
    assert result.status == ValidationStatus.INPUT_REASSIGNMENT
    assert any("scale" in r for r in result.input_preservation.reasons)


def test_assigned_outputs():
    assert assigned_outputs("%%time\na, b = 1, 2\n_c = 3\nd: int = 4\ne = f = 5") == (
        "a",
        "b",
        "d",
        "e",
        "f",
    )
    assert assigned_outputs("not python (") == ()


def test_rejected_statistics_on_fan_out_merge_are_surfaced(shell, capsys):
    """Bug D: for a many-to-many merge the frozen guard rejects correct Tier 1 statistics
    (~1e8 output rows) and keeps the Tier 0 prior, so the cell was a silent, very wrong OK.
    The estimate is unchanged (frozen); the contradiction is now shown and triggers review."""
    rng = np.random.default_rng(42)
    n = 300_000
    shell.user_ns["orders"] = pd.DataFrame(
        {"store_id": rng.integers(0, 200, n), "amount": rng.random(n)}
    )
    shell.user_ns["o2"] = shell.user_ns["orders"][["store_id", "amount"]].copy()
    session = get_session(shell)
    capsys.readouterr()
    shell.run_cell("%%nexus\npairs = orders.merge(o2, on='store_id')")
    out = capsys.readouterr().out
    assert "pairs" not in shell.user_ns
    assert "rejected by the sanity guard" in out and "output rows" in out
    assert session.opportunity is not None
    assert any("contradict" in r for r in session.opportunity.reasons)


def test_dashboard_survives_a_later_cell_without_operations(shell):
    """Bug (found running the demo): a later cell with no known operation blanked the dashboard
    and explain to "no analysed cell" although the session had an analysed target."""
    session = get_session(shell)
    shell.run_cell("out = df.sort_values('b')")
    shell.run_cell("n = 1 + 1")
    view = session.dashboard()
    assert "No analysed cell" not in view._repr_html_()
    assert "sort_values" in view._repr_html_()
    assert "sort_values" in session.explain()
