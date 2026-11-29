"""Integration tests for ``%nexus optimize``, result presentation, and error isolation."""

from __future__ import annotations

import io
import json
import urllib.error
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from IPython.core.interactiveshell import InteractiveShell
from traitlets.config import Config

from nexus.ai_context import hash_source
from nexus.ai_validate import ValidationStatus
from nexus.extension import get_session
from nexus.session import OptimizationLifecycleStatus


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


def test_optimize_without_previous_cell_report(shell, capsys) -> None:
    shell.run_cell("%nexus optimize")
    out = capsys.readouterr().out
    assert "no analysed cell yet" in out.lower()


def test_optimize_empty_cell_does_not_replace_valid_or_missing_report(shell, capsys) -> None:
    shell.run_cell("   \n  ")
    shell.run_cell("%nexus optimize")
    out = capsys.readouterr().out
    assert "no analysed cell yet" in out.lower()


def test_optimize_disabled_ollama(shell, capsys, monkeypatch) -> None:
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "false")
    shell.user_ns["df"] = pd.DataFrame({"a": np.arange(1000, dtype=np.int64)})
    shell.run_cell("out = df.copy()")
    capsys.readouterr()

    with patch("urllib.request.urlopen") as mock_open:
        shell.run_cell("%nexus optimize")
        out = capsys.readouterr().out
        assert "disabled" in out.lower()
        mock_open.assert_not_called()


def test_optimize_full_jupyter_flow_and_existing_commands_unaffected(
    shell, capsys, monkeypatch
) -> None:
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "true")
    monkeypatch.setenv("NEXUS_OLLAMA_MODEL", "qwen2.5-coder:7b")

    shell.user_ns["df"] = pd.DataFrame({"a": np.arange(5000, dtype=np.int64)})
    orig_code = "tmp = df.copy()\nout = tmp.sort_values('a')"
    shell.run_cell(orig_code)
    capsys.readouterr()

    session = get_session(shell)
    assert session is not None
    orig_report = session.last_report

    model_json = {
        "title": "Remove redundant copy before sort_values",
        "alternative_code": "out = df.sort_values('a')",
        "rationale": ["Avoids copying the entire DataFrame before sorting."],
        "assumptions": ["'tmp' is not needed by later cells."],
        "tradeoffs": ["'tmp' is not defined."],
    }
    chat_payload = {
        "model": "qwen2.5-coder:7b",
        "message": {"role": "assistant", "content": json.dumps(model_json)},
    }

    with patch("urllib.request.urlopen", return_value=_FakeResponse(chat_payload)):
        shell.run_cell("%nexus optimize")

    out = capsys.readouterr().out
    assert "AI optimization: Remove redundant copy before sort_values" in out
    assert "not benchmarked" in out.lower()
    assert "Original cell:" in out
    assert "AI-generated alternative" in out
    assert "Static validation: STATIC_CHECKS_PASSED" in out
    assert "Resource comparison (NEXUS estimates):" in out
    assert "Predicted RAM savings" in out

    # Original state and normal NEXUS commands remain intact
    assert session.last_report is orig_report
    assert session.last_source == orig_code
    shell.run_cell("%nexus status")
    assert "NEXUS: on" in capsys.readouterr().out
    shell.run_cell("%nexus explain")
    assert "sort_values" in capsys.readouterr().out
    shell.run_cell("%nexus suggestions")
    _ = capsys.readouterr().out


def test_optimize_unavailable_missing_model_and_invalid_json(
    shell, capsys, monkeypatch
) -> None:
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "true")
    monkeypatch.setenv("NEXUS_OLLAMA_MODEL", "qwen2.5-coder:7b")

    shell.user_ns["df"] = pd.DataFrame({"a": np.arange(500, dtype=np.int64)})
    shell.run_cell("out = df.sort_values('a')")
    capsys.readouterr()

    # Connection error
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError(ConnectionRefusedError("refused")),
    ):
        shell.run_cell("%nexus optimize")
    assert "optimization failed (connection)" in capsys.readouterr().out.lower()

    # Missing model (404)
    err = urllib.error.HTTPError(
        url="http://localhost:11434/api/chat",
        code=404,
        msg="Not Found",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(b'{"error":"model not found"}'),
    )
    with patch("urllib.request.urlopen", side_effect=err):
        shell.run_cell("%nexus optimize")
    assert "optimization failed (model_not_found)" in capsys.readouterr().out.lower()

    # Malformed JSON response
    bad_payload = {"model": "qwen2.5-coder:7b", "message": {"role": "assistant", "content": "{bad"}}
    with patch("urllib.request.urlopen", return_value=_FakeResponse(bad_payload)):
        shell.run_cell("%nexus optimize")
    assert "optimization failed (invalid_response)" in capsys.readouterr().out.lower()

    # Normal NEXUS analysis still works afterwards
    shell.run_cell("out2 = df.copy()")
    assert get_session(shell).last_source == "out2 = df.copy()"


def test_optimize_discards_stale_result_when_new_cell_runs_mid_generation(
    shell, capsys, monkeypatch
) -> None:
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "true")
    monkeypatch.setenv("NEXUS_OLLAMA_MODEL", "qwen2.5-coder:7b")

    shell.user_ns["df"] = pd.DataFrame({"a": np.arange(500, dtype=np.int64)})
    shell.run_cell("out = df.copy()")
    capsys.readouterr()

    session = get_session(shell)
    assert session is not None

    model_json = {
        "title": "Stale optimization",
        "alternative_code": "out = df",
        "rationale": ["No copy."],
        "assumptions": [],
        "tradeoffs": [],
    }
    chat_payload = {
        "model": "qwen2.5-coder:7b",
        "message": {"role": "assistant", "content": json.dumps(model_json)},
    }

    def _mutate_during_call(*_args, **_kwargs):
        # Simulate another cell being analyzed while Ollama was generating.
        session._cell_seq += 1
        session.last_source = "other = df.sort_values('a')"
        return _FakeResponse(chat_payload)

    with patch("urllib.request.urlopen", side_effect=_mutate_during_call):
        shell.run_cell("%nexus optimize")

    out = capsys.readouterr().out
    assert "stale" in out.lower()
    assert "Stale optimization" not in out
    assert session.last_optimization is not None
    assert session.last_optimization.status == OptimizationLifecycleStatus.STALE
    assert session.last_optimization.is_stale(
        current_source=session.last_source, current_cell_seq=session._cell_seq
    )
    assert not session.last_optimization.is_eligible_for_approval(
        current_source=session.last_source, current_cell_seq=session._cell_seq
    )


def test_optimization_record_lifecycle_and_invalidation(
    shell, capsys, monkeypatch
) -> None:
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "true")
    monkeypatch.setenv("NEXUS_OLLAMA_MODEL", "qwen2.5-coder:7b")

    shell.user_ns["df"] = pd.DataFrame({"a": np.arange(1000, dtype=np.int64)})
    orig_code = "tmp = df.copy()\nout = tmp.sort_values('a')"
    shell.run_cell(orig_code)
    capsys.readouterr()

    session = get_session(shell)
    assert session is not None
    assert session.last_optimization is None

    model_json = {
        "title": "Avoid copy",
        "alternative_code": "out = df.sort_values('a')",
        "rationale": ["No copy needed."],
        "assumptions": [],
        "tradeoffs": [],
    }
    chat_payload = {
        "model": "qwen2.5-coder:7b",
        "message": {"role": "assistant", "content": json.dumps(model_json)},
    }

    with patch("urllib.request.urlopen", return_value=_FakeResponse(chat_payload)):
        shell.run_cell("%nexus optimize")
    capsys.readouterr()

    rec = session.last_optimization
    assert rec is not None
    assert rec.original_source == orig_code
    assert rec.candidate_code == "out = df.sort_values('a')"
    assert rec.source_hash == hash_source(orig_code)
    assert rec.cell_seq == session._cell_seq
    assert rec.snapshot_id == rec.snapshot.snapshot_id
    assert session.last_snapshot_id == rec.snapshot_id
    assert rec.validation is not None
    assert rec.validation.status == ValidationStatus.STATIC_CHECKS_PASSED
    assert rec.original_summary is not None and rec.candidate_summary is not None
    assert rec.status == OptimizationLifecycleStatus.READY
    assert session.is_last_optimization_eligible_for_approval()
    assert rec.is_eligible_for_approval(
        current_source=session.last_source,
        current_cell_seq=session._cell_seq,
        current_snapshot_id=session.last_snapshot_id,
    )

    # Mismatched snapshot ID must make the record stale and ineligible.
    assert rec.is_stale(
        current_source=session.last_source,
        current_cell_seq=session._cell_seq,
        current_snapshot_id="mismatched-snapshot-id",
    )
    assert (
        rec.lifecycle_status(
            current_source=session.last_source,
            current_cell_seq=session._cell_seq,
            current_snapshot_id="mismatched-snapshot-id",
        )
        == OptimizationLifecycleStatus.STALE
    )
    assert not rec.is_eligible_for_approval(
        current_source=session.last_source,
        current_cell_seq=session._cell_seq,
        current_snapshot_id="mismatched-snapshot-id",
    )
    saved_snapshot_id = session.last_snapshot_id
    session.last_snapshot_id = "mismatched-snapshot-id"
    assert not session.is_last_optimization_eligible_for_approval()
    session.last_snapshot_id = None
    assert not session.is_last_optimization_eligible_for_approval()
    session.last_snapshot_id = saved_snapshot_id

    # Empty and whitespace-only candidates must be ineligible.
    from dataclasses import replace

    empty_rec = replace(rec, candidate_code="")
    ws_rec = replace(rec, candidate_code="   \n\t  ")
    assert not empty_rec.is_eligible_for_approval(
        current_source=session.last_source,
        current_cell_seq=session._cell_seq,
        current_snapshot_id=session.last_snapshot_id,
    )
    assert not ws_rec.is_eligible_for_approval(
        current_source=session.last_source,
        current_cell_seq=session._cell_seq,
        current_snapshot_id=session.last_snapshot_id,
    )

    # A failed second optimization attempt must not leave the older candidate eligible.
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError(ConnectionRefusedError("refused")),
    ):
        shell.run_cell("%nexus optimize")
    capsys.readouterr()
    assert session.last_optimization is not None
    assert session.last_optimization.status == OptimizationLifecycleStatus.FAILED
    assert not session.is_last_optimization_eligible_for_approval()
    assert not session.last_optimization.is_eligible_for_approval(
        current_source=session.last_source, current_cell_seq=session._cell_seq
    )
    assert session.last_optimization is not rec

    # Re-optimize successfully, then raise an exception during a subsequent optimization ->
    # must invalidate the prior READY candidate.
    with patch("urllib.request.urlopen", return_value=_FakeResponse(chat_payload)):
        shell.run_cell("%nexus optimize")
    capsys.readouterr()
    assert session.last_optimization is not None
    assert session.last_optimization.status == OptimizationLifecycleStatus.READY
    assert session.is_last_optimization_eligible_for_approval()

    with patch("urllib.request.urlopen", side_effect=RuntimeError("unexpected failure")):
        with pytest.raises(RuntimeError, match="unexpected failure"):
            session.optimize_last_cell()
    assert session.last_optimization is not None
    assert session.last_optimization.status == OptimizationLifecycleStatus.STALE
    assert session.last_optimization.invalidated is True
    assert not session.is_last_optimization_eligible_for_approval()
    assert not session.last_optimization.is_eligible_for_approval(
        current_source=session.last_source, current_cell_seq=session._cell_seq
    )

    # Re-optimize successfully, then run a subsequent cell -> must invalidate record.
    with patch("urllib.request.urlopen", return_value=_FakeResponse(chat_payload)):
        shell.run_cell("%nexus optimize")
    capsys.readouterr()
    rec2 = session.last_optimization
    assert rec2 is not None and rec2.status == OptimizationLifecycleStatus.READY
    assert session.is_last_optimization_eligible_for_approval()

    shell.run_cell("z = df.copy()")
    assert session.last_optimization is not None
    assert session.last_optimization.status == OptimizationLifecycleStatus.STALE
    assert not session.is_last_optimization_eligible_for_approval()
    assert session.last_optimization.is_stale(
        current_source=session.last_source, current_cell_seq=session._cell_seq
    )
    assert not session.last_optimization.is_eligible_for_approval(
        current_source=session.last_source, current_cell_seq=session._cell_seq
    )
