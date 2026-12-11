"""Unit tests for Phase 6A: nexus.ai_diagnostics (mocked HTTP)."""

from __future__ import annotations

import json
import urllib.error
from unittest.mock import patch

from nexus.ai_diagnostics import run_ollama_diagnostics
from nexus.ollama_client import OllamaConfig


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


def test_diagnostics_disabled_makes_no_network_calls(monkeypatch) -> None:
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "false")
    with patch("urllib.request.urlopen") as mock_open:
        report = run_ollama_diagnostics()
        assert report.ready is False
        assert report.enabled is False
        assert report.checks[0].name == "configuration"
        assert report.checks[0].ok is False
        mock_open.assert_not_called()


def test_diagnostics_invalid_config(monkeypatch) -> None:
    monkeypatch.setenv("NEXUS_OLLAMA_ENABLED", "true")
    monkeypatch.setenv("NEXUS_OLLAMA_TIMEOUT", "-1")
    report = run_ollama_diagnostics()
    assert report.ready is False
    assert report.checks[0].name == "configuration"
    assert report.checks[0].ok is False


def test_diagnostics_service_unavailable() -> None:
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError(ConnectionRefusedError("refused")),
    ):
        report = run_ollama_diagnostics(cfg)
    assert report.ready is False
    assert [c.name for c in report.checks] == ["configuration", "service_connectivity"]
    assert report.checks[1].ok is False
    assert "ollama serve" in (report.checks[1].hint or "")


def test_diagnostics_missing_model() -> None:
    cfg = OllamaConfig(enabled=True, model="missing:7b")
    tags = {"models": [{"name": "qwen2.5-coder:7b"}]}
    with patch("urllib.request.urlopen", return_value=_FakeResponse(tags)):
        report = run_ollama_diagnostics(cfg)
    assert report.ready is False
    assert [c.name for c in report.checks] == [
        "configuration",
        "service_connectivity",
        "model_availability",
    ]
    assert report.checks[2].ok is False
    assert report.installed_models == ("qwen2.5-coder:7b",)


def test_diagnostics_generation_probe_failures() -> None:
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    tags = {"models": [{"name": "qwen2.5-coder:7b"}]}

    # Empty response
    with patch(
        "urllib.request.urlopen",
        side_effect=[
            _FakeResponse(tags),
            _FakeResponse(tags),
            _FakeResponse({"message": {"role": "assistant", "content": ""}}),
        ],
    ):
        rep_empty = run_ollama_diagnostics(cfg)
    assert rep_empty.ready is False
    assert rep_empty.checks[-1].name == "generation_probe"
    assert "empty" in rep_empty.checks[-1].detail.lower()

    # Malformed JSON
    with patch(
        "urllib.request.urlopen",
        side_effect=[
            _FakeResponse(tags),
            _FakeResponse(tags),
            _FakeResponse({"message": {"role": "assistant", "content": "{bad"}}),
        ],
    ):
        rep_bad = run_ollama_diagnostics(cfg)
    assert rep_bad.ready is False
    assert "malformed json" in rep_bad.checks[-1].detail.lower()

    # Timeout
    with patch(
        "urllib.request.urlopen",
        side_effect=[_FakeResponse(tags), _FakeResponse(tags), TimeoutError("timed out")],
    ):
        rep_timeout = run_ollama_diagnostics(cfg)
    assert rep_timeout.ready is False
    assert "timed out" in rep_timeout.checks[-1].detail.lower()


def test_diagnostics_full_success() -> None:
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    tags = {"models": [{"name": "qwen2.5-coder:7b"}]}
    probe = {"message": {"role": "assistant", "content": json.dumps({"status": "ok"})}}
    with patch(
        "urllib.request.urlopen",
        side_effect=[_FakeResponse(tags), _FakeResponse(tags), _FakeResponse(probe)],
    ):
        report = run_ollama_diagnostics(cfg)
    assert report.ready is True
    assert len(report.checks) == 4
    assert all(c.ok for c in report.checks)
    rendered = report.format()
    assert "ready=True" in rendered
    assert "[PASS] generation_probe" in rendered
