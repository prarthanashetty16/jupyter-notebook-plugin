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
from nexus.session import OptimizationLifecycleStatus, locate_downstream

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


def test_unparseable_cell_is_an_incomplete_classification_not_an_empty_one():
    out = classify_outputs("def (")
    assert out.complete is False
    assert "could not be parsed" in out.failure and "SyntaxError" in out.failure
    ok = classify_outputs("tmp = df.copy()\nout = tmp.sort_values('a')")
    assert ok.complete is True and ok.failure == ""


def test_nested_bindings_are_recognised_and_kept_conservatively():
    # Bound only inside a loop body, consumed only inside that loop: its final value may be a
    # result of the cell, so it is required (it was previously invisible to the classifier).
    src = "for c in cols:\n    tmp = df[c] * 2\n    acc = acc + tmp\n"
    out = classify_outputs(src)
    assert set(out.required) == {"c", "tmp", "acc"} and out.intermediate == ()
    # Branches, while, with, try/except/else/finally, match and walrus all bind.
    src = (
        "if flag:\n    a = df.copy()\nelse:\n    a = df.head()\n"
        "while n:\n    b = n\n    n = n - 1\n"
        "with open(p) as fh:\n    c = fh.read()\n"
        "try:\n    d = g()\nexcept ValueError as err:\n    e = 1\nelse:\n    f = 2\n"
        "finally:\n    h = 3\n"
        "match cmd:\n    case [x, *rest]:\n        y = x\n    case {'k': v, **others}:\n"
        "        y = v\n"
        "if (w := len(df)) > 0:\n    pass\n"
    )
    out = classify_outputs(src)
    assert list(out.required) == [
        "a", "b", "n", "fh", "c", "d", "e", "f", "h", "x", "rest", "y", "v", "others", "w"
    ]  # fmt: skip
    assert "err" not in out.required  # ``except ... as err`` is unbound after the handler
    # Function, class, lambda and comprehension scopes do not bind cell names.
    src = "def f():\n    local = 1\nclass K:\n    attr = 2\nsq = [i * i for i in range(3)]"
    assert list(classify_outputs(src).required) == ["sq"]


def test_nested_binding_consumed_by_a_later_statement_is_an_intermediate():
    src = "if flag:\n    work = df.dropna()\nelse:\n    work = df\nres = work.sum()"
    out = classify_outputs(src)
    assert out.intermediate == ("work",) and set(out.required) == {"res"}
    # ...unless a later binding in a nested block leaves its final value unread
    src = "work = df.copy()\nres = work.sum()\nif flag:\n    work = df.dropna()"
    out = classify_outputs(src)
    assert set(out.required) == {"work", "res"} and out.intermediate == ()


def test_multiple_nested_assignments_use_the_final_enclosing_statement():
    src = "tmp = df.copy()\nfor c in cols:\n    tmp = tmp.assign(**{c: 1})\nout = tmp.sum()"
    out = classify_outputs(src)
    assert out.intermediate == ("tmp",) and set(out.required) == {"c", "out"}
    # deterministic, source-ordered output
    assert classify_outputs(src) == out


def test_unknown_later_cells_keep_every_bound_name():
    out = classify_outputs("tmp = df.copy()\nout = tmp.sort_values('a')", None)
    assert out.complete and out.intermediate == ()
    assert set(out.required) == {"tmp", "out"}
    assert "could not be identified" in out.required["tmp"]


def test_unparseable_later_cell_counts_every_identifier_as_read():
    out = classify_outputs("tmp = df.copy()\nout = tmp.sort_values('a')", ["!ls\nprint(tmp"])
    assert out.required["tmp"] == "read by a later cell"


# --- notebook history matching --------------------------------------------------------------

T = "tmp = orders.copy()\nout = tmp.sort_values('amount')"


def test_locate_downstream_uses_the_position_not_the_last_matching_entry():
    # [0] unused, [1] target, [2] reads tmp, [3] an identical re-run that was NOT analysed
    hist = ["", T, "n = len(tmp)", T]
    assert locate_downstream(hist, T, 1, from_preview=False) == ("n = len(tmp)", T)
    # an overlapping later entry (the target inside a string) is not mistaken for the target
    hist = ["", T, "n = len(tmp)", f'notes = """{T}\n"""']
    assert locate_downstream(hist, T, 1, from_preview=False)[0] == "n = len(tmp)"
    # a front end that stores the input before pre_run_cell: the entry is one slot earlier
    late = locate_downstream(["", T, "n = len(tmp)"], T, 2, from_preview=False)
    assert late == ("n = len(tmp)",)


def test_locate_downstream_preview_and_line_endings():
    hist = ["", "%%nexus\r\n" + T.replace("\n", "\r\n") + "\n", "%nexus optimize", "print(out)"]
    assert locate_downstream(hist, T, 2, from_preview=True) == ("print(out)",)
    # a %%nexus entry is not the target of an ordinary run, and vice versa
    assert locate_downstream(["", "%%nexus\n" + T, "x"], T, 1, from_preview=False) is None
    assert locate_downstream(["", T, "x"], T, 2, from_preview=True) is None


def test_locate_downstream_fails_safe_when_unmatched():
    # nothing stored since the analysis: no later cell can exist
    assert locate_downstream(["", "a = 1"], T, 2, from_preview=False) == ()
    # later entries exist but the target's own entry is not where it must be: unknown
    assert locate_downstream(["", "a = 1", "b = tmp"], T, 1, from_preview=False) is None
    assert locate_downstream(["", T, "x"], T, None, from_preview=False) is None
    assert locate_downstream(["", "x" + T, "y"], T, 1, from_preview=False) is None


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


# --- fail-safe classification and history matching in %nexus optimize ----------------------


def test_malformed_source_refuses_optimization_without_calling_the_model(shell):
    import dataclasses

    shell.run_cell("tmp = orders.copy()\nout = tmp.sort_values('amount')")
    session = get_session(shell)
    session.target = dataclasses.replace(session.target, source="out = tmp.sort_values(")
    with patch("urllib.request.urlopen") as mock_open:
        out = session.optimize_last_cell()
    mock_open.assert_not_called()
    assert "output classification failed" in out
    assert "Optimization was not attempted" in out
    assert session.last_optimization is None
    assert "nothing to approve" in session.approve(insert=True)


def test_repeated_identical_cell_does_not_hide_a_downstream_reader(shell):
    session = get_session(shell)
    shell.run_cell(T, store_history=True)
    shell.run_cell("n_rows = len(tmp)", store_history=True)
    shell.run_cell("%nexus off", store_history=True)
    shell.run_cell(T, store_history=True)  # same source again, not analysed: target unchanged
    shell.run_cell("%nexus on", store_history=True)
    _optimize(shell, "out = orders.sort_values('amount')")
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "tmp" in " ".join(v.input_preservation.reasons)


def test_overlapping_later_source_does_not_hide_a_downstream_reader(shell):
    session = get_session(shell)
    shell.run_cell(T, store_history=True)
    shell.run_cell("n_rows = len(tmp)", store_history=True)
    shell.run_cell(f'notes = """{T}\n"""', store_history=True)  # contains T, no operation
    assert session.target.source == T
    _optimize(shell, "out = orders.sort_values('amount')")
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "tmp" in " ".join(v.input_preservation.reasons)


def test_unmatched_history_keeps_every_output(shell):
    session = get_session(shell)
    shell.run_cell(T)  # analysed but not stored in history
    shell.run_cell("x_other = 1", store_history=True)  # a later entry exists
    assert session._downstream_sources(session.target) is None
    _optimize(shell, "out = orders.sort_values('amount')")
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "tmp" in " ".join(v.input_preservation.reasons)


def test_candidate_binding_required_outputs_through_a_tuple_target_is_accepted(shell):
    shell.run_cell("%%nexus\n" + DEMO_CELL)
    _optimize(
        shell,
        "per_store_qty, best = (\n"
        "    orders.groupby('store_id')['quantity'].sum(),\n"
        "    orders.sort_values('amount').drop_duplicates(['customer_id']),\n"
        ")",
    )
    assert get_session(shell).last_optimization.validation.input_preservation.ok


def test_required_output_bound_only_in_a_function_blocks_approval_and_insertion(shell):
    shell.run_cell("%%nexus\n" + DEMO_CELL)
    session = get_session(shell)
    _optimize(
        shell,
        "def f():\n"
        "    per_store_qty = orders.groupby('store_id')['quantity'].sum()\n"
        "    return per_store_qty\n"
        "f()\n"
        "best = orders.sort_values('amount').drop_duplicates(['customer_id'])",
    )
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "per_store_qty" in " ".join(v.input_preservation.reasons)
    plain, insert, inserted = _approval_attempts(shell)
    assert "approval refused" in plain and "approval refused" in insert
    assert inserted == []


def test_deleted_required_output_blocks_approval_and_insertion(shell):
    shell.run_cell("%%nexus\n" + DEMO_CELL)
    session = get_session(shell)
    _optimize(
        shell,
        "per_store_qty = orders.groupby('store_id')['quantity'].sum()\n"
        "best = orders.sort_values('amount').drop_duplicates(['customer_id'])\n"
        "del per_store_qty",
    )
    v = session.last_optimization.validation
    assert v.status == ValidationStatus.MISSING_REQUIRED_OUTPUT
    assert "per_store_qty" in " ".join(v.input_preservation.reasons)
    plain, insert, inserted = _approval_attempts(shell)
    assert "approval refused" in plain and "approval refused" in insert
    assert inserted == []
