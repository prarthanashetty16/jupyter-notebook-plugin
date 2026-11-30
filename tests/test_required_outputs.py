"""Required-output validation of AI candidates (Phase 2 fix).

Bug: ``%nexus optimize`` never passed the cell's outputs to ``validate_candidate``, so a Qwen
candidate that dropped ``per_store_qty`` was STATIC_CHECKS_PASSED and eligible for approval.
Ollama is replaced by a fake HTTP response; nothing here executes a candidate.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from IPython.core.interactiveshell import InteractiveShell
from traitlets.config import Config

from nexus.ai_context import classify_outputs
from nexus.ai_validate import ValidationStatus
from nexus.demo_support import make_retail_data
from nexus.extension import get_session
from nexus.session import OptimizationLifecycleStatus

DEMO_CELL = (
    "work = orders.copy()\n"
    'work = work.sort_values("amount")\n'
    'per_store_qty = work.groupby("store_id")["quantity"].sum()\n'
    'best = orders.sort_values("amount").drop_duplicates(["customer_id"])'
)


class _FakeResponse:
    def __init__(self, code: str) -> None:
        body = {
            "title": "candidate",
            "alternative_code": code,
            "rationale": ["r"],
            "assumptions": [],
            "tradeoffs": [],
        }
        payload = {"model": "fake:1b", "message": {"content": json.dumps(body)}}
        self._data = json.dumps(payload).encode("utf-8")
        self.status = 200

    def read(self, n: int = -1) -> bytes:
        return self._data if n < 0 else self._data[:n]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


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
    ip.user_ns["orders"] = make_retail_data(20_000)["orders"]
    yield ip
    ip.run_line_magic("unload_ext", "nexus")
    InteractiveShell.clear_instance()


def _optimize(shell, code: str) -> str:
    with patch("urllib.request.urlopen", return_value=_FakeResponse(code)):
        return get_session(shell).optimize_last_cell()


# --- classification -------------------------------------------------------------------------


def test_demo_cell_outputs_and_intermediates():
    out = classify_outputs(DEMO_CELL)
    assert set(out.required) == {"per_store_qty", "best"}
    assert out.intermediate == ("work",)


def test_read_later_in_cell_is_not_enough_to_be_temporary():
    # downstream read: required although consumed inside the cell
    out = classify_outputs("tmp = df.copy()\nout = tmp.sort_values('a')", ["print(tmp.shape)"])
    assert out.required["tmp"] == "read by a later cell"
    # displayed by the trailing expression: required
    out = classify_outputs("best = df.head()\nn = len(best)\nbest")
    assert "best" in out.required and out.intermediate == ()
    # without any later evidence it is an intermediate
    assert classify_outputs("tmp = df.copy()\nout = tmp.sort_values('a')").intermediate == ("tmp",)


def test_multiple_assignments_use_the_final_binding():
    src = "r = a.sort_values('x')\nr = r.head()\nr2 = r.copy()\nr = 5"
    out = classify_outputs(src)
    assert set(out.required) == {"r", "r2"}  # r's FINAL value is never read: a result
    src = "%%time\nwork = df.copy()\nwork = work.dropna()\nres = work.sum()"
    out = classify_outputs(src)
    assert out.intermediate == ("work",) and set(out.required) == {"res"}
    out = classify_outputs("x, y = f()\nz = x + 1")
    assert set(out.required) == {"y", "z"} and out.intermediate == ("x",)


def test_unparseable_cell_requires_nothing():
    assert classify_outputs("def (").required == {}


# --- live %nexus optimize -------------------------------------------------------------------


def test_candidate_dropping_per_store_qty_is_rejected_and_not_approvable(shell):
    """The exact Phase 1 failure: the alternative never assigns ``per_store_qty``."""
    shell.run_cell("%%nexus\n" + DEMO_CELL)
    session = get_session(shell)
    out = _optimize(
        shell,
        "work = orders.sort_values('amount')\nbest = work.drop_duplicates(['customer_id'])",
    )
    record = session.last_optimization
    assert record.validation.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "per_store_qty" in " ".join(record.validation.input_preservation.reasons)
    assert "Static validation: MISSING_REQUIRED_OUTPUT" in out
    assert record.status == OptimizationLifecycleStatus.READY  # generated; lifecycle unchanged
    assert not session.is_last_optimization_eligible_for_approval()
    status = session.optimization_status()
    assert "NOT eligible" in status and "per_store_qty" in status
    inserted = []
    with patch.object(shell, "set_next_input", side_effect=lambda *a, **k: inserted.append(a)):
        assert "approval refused" in session.approve()
        assert "approval refused" in session.approve(insert=True)
    assert inserted == []  # never inserted


def test_dropping_only_the_intermediate_work_is_allowed(shell):
    shell.run_cell("%%nexus\n" + DEMO_CELL)
    session = get_session(shell)
    out = _optimize(
        shell,
        "ranked = orders.sort_values('amount')\n"
        "per_store_qty = ranked.groupby('store_id')['quantity'].sum()\n"
        "best = ranked.drop_duplicates(['customer_id'])",
    )
    assert session.last_optimization.validation.input_preservation.ok
    assert session.is_last_optimization_eligible_for_approval()
    assert "no longer assigns work (treated as intermediate)" in out


def test_legitimate_tmp_removal_is_allowed(shell):
    shell.run_cell("tmp = orders.copy()\nout = tmp.sort_values('amount')")
    session = get_session(shell)
    _optimize(shell, "out = orders.sort_values('amount')")
    assert session.last_optimization.validation.input_preservation.ok
    assert session.is_last_optimization_eligible_for_approval()


def test_downstream_reference_makes_tmp_required(shell):
    session = get_session(shell)
    shell.run_cell("tmp = orders.copy()\nout = tmp.sort_values('amount')", store_history=True)
    shell.run_cell("n_rows = len(tmp)", store_history=True)  # a later cell reads tmp
    assert session.target is not None and "tmp = orders.copy()" in session.target.source
    _optimize(shell, "out = orders.sort_values('amount')")
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "tmp" in " ".join(v.input_preservation.reasons)
    assert not session.is_last_optimization_eligible_for_approval()


def test_prompt_names_required_outputs_and_removable_intermediates(shell):
    shell.run_cell("%%nexus\n" + DEMO_CELL)
    sent = {}

    def fake(req, timeout=None):
        sent["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResponse("per_store_qty = 1\nbest = 2")

    with patch("urllib.request.urlopen", side_effect=fake):
        get_session(shell).optimize_last_cell()
    user = sent["body"]["messages"][1]["content"]
    assert "MUST be assigned in your replacement cell: per_store_qty, best" in user
    assert "you may remove them): work" in user


# --- Phase 3: unverified candidates and the same-cell / downstream edge case -------------


def _approval_attempts(shell) -> tuple[str, str, list]:
    session = get_session(shell)
    inserted: list = []
    with patch.object(shell, "set_next_input", side_effect=lambda *a, **k: inserted.append(a)):
        plain = session.approve()
        insert = session.approve(insert=True)
    return plain, insert, inserted


def test_unknown_coverage_candidate_is_not_approvable_or_insertable(shell):
    """Static checks pass, but NEXUS cannot estimate ``nunique`` in the candidate: the resource
    comparison is incomplete, so the candidate is unverified and both approval paths refuse it."""
    shell.run_cell("tmp = orders.copy()\nout = tmp.sort_values('amount')")
    session = get_session(shell)
    _optimize(shell, "out = orders.sort_values('amount')\ncounts = orders.nunique()")
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.UNKNOWN_COVERAGE
    assert v.syntax_ok and v.safety.safe and v.input_preservation.ok
    assert not session.is_last_optimization_eligible_for_approval()
    assert "resource comparison incomplete" in session.optimization_status()
    plain, insert, inserted = _approval_attempts(shell)
    assert "approval refused" in plain and "approval refused" in insert
    assert inserted == []


def test_verified_candidate_is_approvable_by_both_commands(shell):
    shell.run_cell("tmp = orders.copy()\nout = tmp.sort_values('amount')")
    code = "approved_marker = 1\nout = orders.sort_values('amount')"
    _optimize(shell, code)
    session = get_session(shell)
    assert session.last_optimization.validation.status not in (
        ValidationStatus.UNKNOWN_COVERAGE,
        ValidationStatus.MISSING_REQUIRED_OUTPUT,
    )
    plain, insert, inserted = _approval_attempts(shell)
    assert "approved candidate" in plain and "NOT executed" in plain
    assert "inserted as a new cell below" in insert
    assert inserted == [(code,)]
    assert "approved_marker" not in shell.user_ns  # approval never executes the candidate


def test_read_later_in_cell_and_by_a_downstream_cell_is_required(shell):
    """``work`` is consumed inside the cell (an intermediate on its own) but a later notebook cell
    reads it, so a candidate that removes ``work`` must be blocked."""
    session = get_session(shell)
    shell.run_cell(DEMO_CELL, store_history=True)
    shell.run_cell("print(work.shape)", store_history=True)
    assert classify_outputs(DEMO_CELL, ["print(work.shape)"]).required["work"] == (
        "read by a later cell"
    )
    _optimize(
        shell,
        "ranked = orders.sort_values('amount')\n"
        "per_store_qty = ranked.groupby('store_id')['quantity'].sum()\n"
        "best = ranked.drop_duplicates(['customer_id'])",
    )
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "work" in " ".join(v.input_preservation.reasons)
    plain, insert, inserted = _approval_attempts(shell)
    assert "approval refused" in plain and "approval refused" in insert and inserted == []


def test_same_cell_without_downstream_reader_still_allows_removing_work(shell):
    shell.run_cell(DEMO_CELL, store_history=True)
    shell.run_cell("print(best.shape)", store_history=True)  # reads an output, not work
    _optimize(
        shell,
        "ranked = orders.sort_values('amount')\n"
        "per_store_qty = ranked.groupby('store_id')['quantity'].sum()\n"
        "best = ranked.drop_duplicates(['customer_id'])",
    )
    assert get_session(shell).last_optimization.validation.input_preservation.ok
