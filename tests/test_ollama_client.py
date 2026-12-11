"""Tests for nexus.ollama_client: configuration, health, model discovery, and errors."""

from __future__ import annotations

import io
import json
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from nexus.ollama_client import (
    DEFAULT_HOST,
    DEFAULT_TIMEOUT_S,
    OllamaClient,
    OllamaConfig,
    OllamaConfigError,
    OllamaConnectionError,
    OllamaDisabledError,
    OllamaModelNotFoundError,
    OllamaResponseError,
    OllamaTimeoutError,
)
from nexus.session import NexusSession


class _FakeResponse:
    def __init__(self, payload: bytes | str, status: int = 200) -> None:
        self._data = payload.encode("utf-8") if isinstance(payload, str) else payload
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._data if n < 0 else self._data[:n]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_config_defaults_disabled() -> None:
    cfg = OllamaConfig.from_env({})
    assert cfg.enabled is False
    assert cfg.host == DEFAULT_HOST
    assert cfg.model == ""
    assert cfg.timeout == DEFAULT_TIMEOUT_S
    assert cfg.is_configured is False


@pytest.mark.parametrize("val", ["true", "TRUE", "1", "yes", "on"])
def test_config_enabled_truthy_values(val: str) -> None:
    cfg = OllamaConfig.from_env(
        {
            "NEXUS_OLLAMA_ENABLED": val,
            "NEXUS_OLLAMA_HOST": "http://127.0.0.1:11434/",
            "NEXUS_OLLAMA_MODEL": "qwen2.5-coder:7b",
            "NEXUS_OLLAMA_TIMEOUT": "45",
        }
    )
    assert cfg.enabled is True
    assert cfg.host == "http://127.0.0.1:11434"
    assert cfg.model == "qwen2.5-coder:7b"
    assert cfg.timeout == 45.0
    assert cfg.is_configured is True


@pytest.mark.parametrize(
    "env",
    [
        {"NEXUS_OLLAMA_ENABLED": "maybe"},
        {"NEXUS_OLLAMA_HOST": "ftp://localhost:11434"},
        {"NEXUS_OLLAMA_HOST": "localhost:11434"},
        {"NEXUS_OLLAMA_TIMEOUT": "0"},
        {"NEXUS_OLLAMA_TIMEOUT": "-5"},
        {"NEXUS_OLLAMA_TIMEOUT": "abc"},
    ],
)
def test_config_invalid_values_raise(env: dict[str, str]) -> None:
    with pytest.raises(OllamaConfigError):
        OllamaConfig.from_env(env)


def test_disabled_client_makes_no_network_calls() -> None:
    client = OllamaClient(OllamaConfig(enabled=False, model="qwen2.5-coder:7b"))
    with patch("urllib.request.urlopen") as mock_urlopen:
        health = client.health_check()
        avail = client.check_model()
        assert health.ok is False
        assert "disabled" in (health.error or "").lower()
        assert avail.available is False
        with pytest.raises(OllamaDisabledError):
            client.list_models()
        with pytest.raises(OllamaDisabledError):
            client.chat([{"role": "user", "content": "hi"}])
        mock_urlopen.assert_not_called()


def test_ordinary_cell_execution_never_calls_ollama() -> None:
    shell = SimpleNamespace(user_ns={})
    session = NexusSession(shell, printer=lambda _msg: None)
    with patch("urllib.request.urlopen") as mock_urlopen:
        session.pre_run_cell(SimpleNamespace(raw_cell="x = 1 + 1"))
        session.post_run_cell()
        mock_urlopen.assert_not_called()


def test_health_check_and_model_discovery_success() -> None:
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    client = OllamaClient(cfg)
    tags_json = json.dumps(
        {
            "models": [
                {"name": "qwen2.5-coder:7b"},
                {"name": "llama3.1:latest"},
            ]
        }
    )
    with patch("urllib.request.urlopen", return_value=_FakeResponse(tags_json)) as mock_open:
        health = client.health_check()
        assert health.ok is True
        assert health.models == ("qwen2.5-coder:7b", "llama3.1:latest")
        assert client.is_model_available() is True
        assert client.is_model_available("llama3.1") is True
        assert client.is_model_available("missing-model") is False
        assert mock_open.call_count == 4


def test_missing_model_check_and_chat_404() -> None:
    cfg = OllamaConfig(enabled=True, model="codellama:13b")
    client = OllamaClient(cfg)
    tags_json = json.dumps({"models": [{"name": "qwen2.5-coder:7b"}]})
    with patch("urllib.request.urlopen", return_value=_FakeResponse(tags_json)):
        avail = client.check_model()
        assert avail.available is False
        assert avail.model == "codellama:13b"
        assert "not installed" in (avail.reason or "").lower()

    err = urllib.error.HTTPError(
        url="http://localhost:11434/api/chat",
        code=404,
        msg="Not Found",
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(b'{"error":"model \'codellama:13b\' not found"}'),
    )
    with patch("urllib.request.urlopen", side_effect=err):
        with pytest.raises(OllamaModelNotFoundError):
            client.chat([{"role": "user", "content": "hello"}])


def test_connection_and_timeout_errors() -> None:
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b", timeout=5.0)
    client = OllamaClient(cfg)

    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError(ConnectionRefusedError("refused")),
    ):
        health = client.health_check()
        assert health.ok is False
        assert "connect" in (health.error or "").lower()
        with pytest.raises(OllamaConnectionError):
            client.list_models()

    with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
        with pytest.raises(OllamaTimeoutError):
            client.chat([{"role": "user", "content": "hi"}])

    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError(TimeoutError("timed out")),
    ):
        with pytest.raises(OllamaTimeoutError):
            client.list_models()


def test_invalid_json_from_ollama_raises_response_error() -> None:
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    client = OllamaClient(cfg)
    with patch("urllib.request.urlopen", return_value=_FakeResponse("{not-json")):
        with pytest.raises(OllamaResponseError):
            client.list_models()
