"""Tests for nexus.ai_optimize: whole-cell AI generation, parsing, and failure handling."""

from __future__ import annotations

import json
import urllib.error
from unittest.mock import patch

import pandas as pd

from nexus.ai_context import ContextBuilder
from nexus.ai_optimize import (
    OPTIMIZATION_RESPONSE_SCHEMA,
    CellOptimizer,
    parse_optimization_response,
)
from nexus.ollama_client import OllamaClient, OllamaConfig
from nexus.pipeline import Pipeline
from nexus.risk import assess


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


def _make_snapshot(source: str = "out = df.copy()\nresult = out.sort_values('a')"):
    df = pd.DataFrame({"a": [3, 1, 2], "b": ["x", "y", "z"]})
    ns = {"df": df, "SECRET_TOKEN": "do-not-send"}
    report = Pipeline(tier=1).run(source, ns)
    risk = assess(report)
    return ContextBuilder().capture(report, risk)


def test_optimize_success_structured_json_and_untrusted_framing() -> None:
    snap = _make_snapshot()
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    optimizer = CellOptimizer(OllamaClient(cfg))

    model_json = {
        "title": "Avoid redundant DataFrame copy before sorting",
        "alternative_code": "result = df.sort_values('a')",
        "rationale": ["Eliminates an extra full-frame copy before sorting."],
        "assumptions": ["Subsequent cells only need 'result', not 'out'."],
        "tradeoffs": ["'out' is no longer bound unless explicitly needed."],
    }
    chat_payload = {
        "model": "qwen2.5-coder:7b",
        "message": {"role": "assistant", "content": json.dumps(model_json)},
        "done": True,
    }

    captured_req = {}

    def _fake_urlopen(req, timeout=None):
        captured_req["url"] = req.full_url
        captured_req["body"] = json.loads(req.data.decode("utf-8"))
        captured_req["timeout"] = timeout
        return _FakeResponse(chat_payload)

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        res = optimizer.optimize(snap)

    assert res.ok is True
    assert res.suggestion is not None
    assert res.suggestion.title == model_json["title"]
    assert res.suggestion.alternative_code == model_json["alternative_code"]
    assert res.suggestion.rationale == tuple(model_json["rationale"])
    assert res.suggestion.assumptions == tuple(model_json["assumptions"])
    assert res.suggestion.tradeoffs == tuple(model_json["tradeoffs"])
    assert res.suggestion.snapshot_id == snap.snapshot_id

    assert captured_req["url"].endswith("/api/chat")
    body = captured_req["body"]
    assert body["stream"] is False
    assert body["format"] == OPTIMIZATION_RESPONSE_SCHEMA
    user_msg = body["messages"][1]["content"]
    assert "<untrusted_cell_source>" in user_msg
    assert "do-not-send" not in user_msg


def test_optimize_never_executes_generated_code() -> None:
    snap = _make_snapshot("x = df.copy()")
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    optimizer = CellOptimizer(OllamaClient(cfg))

    model_json = {
        "title": "Dangerous code test",
        "alternative_code": "raise RuntimeError('MUST_NOT_EXECUTE')",
        "rationale": ["Test"],
        "assumptions": [],
        "tradeoffs": [],
    }
    chat_payload = {
        "model": "qwen2.5-coder:7b",
        "message": {"role": "assistant", "content": json.dumps(model_json)},
    }
    with patch("urllib.request.urlopen", return_value=_FakeResponse(chat_payload)):
        res = optimizer.optimize(snap)
    assert res.ok is True
    assert res.suggestion is not None
    assert "MUST_NOT_EXECUTE" in res.suggestion.alternative_code


def test_optimize_rejects_stale_snapshot_without_calling_ollama() -> None:
    snap = _make_snapshot("x = df.copy()")
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    optimizer = CellOptimizer(OllamaClient(cfg))

    with patch("urllib.request.urlopen") as mock_open:
        res = optimizer.optimize(snap, current_source="x = df.sort_values('a')")
        assert res.ok is False
        assert res.error_kind == "stale"
        mock_open.assert_not_called()


def test_optimize_disabled_returns_graceful_error() -> None:
    snap = _make_snapshot()
    optimizer = CellOptimizer(OllamaClient(OllamaConfig(enabled=False, model="qwen2.5-coder:7b")))
    with patch("urllib.request.urlopen") as mock_open:
        res = optimizer.optimize(snap)
        assert res.ok is False
        assert res.error_kind == "disabled"
        mock_open.assert_not_called()


def test_optimize_handles_invalid_responses() -> None:
    snap = _make_snapshot()
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    optimizer = CellOptimizer(OllamaClient(cfg))

    bad_payloads = [
        {"message": {"role": "assistant", "content": ""}},
        {"message": {"role": "assistant", "content": "{not json"}},
        {"message": {"role": "assistant", "content": json.dumps([1, 2, 3])}},
        {"message": {"role": "assistant", "content": json.dumps({"title": "only title"})}},
        {
            "message": {
                "role": "assistant",
                "content": json.dumps(
                    {
                        "title": "t",
                        "alternative_code": "x = 1",
                        "rationale": "not-a-list",
                        "assumptions": [],
                        "tradeoffs": [],
                    }
                ),
            }
        },
        {"error": "model failed to load"},
    ]

    for payload in bad_payloads:
        with patch("urllib.request.urlopen", return_value=_FakeResponse(payload)):
            res = optimizer.optimize(snap)
            assert res.ok is False
            assert res.error_kind == "invalid_response"


def test_optimize_handles_connection_and_timeout_failures() -> None:
    snap = _make_snapshot()
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b", timeout=10.0)
    optimizer = CellOptimizer(OllamaClient(cfg))

    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError(ConnectionRefusedError("refused")),
    ):
        res = optimizer.optimize(snap)
        assert res.ok is False
        assert res.error_kind == "connection"

    with patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
        res = optimizer.optimize(snap)
        assert res.ok is False
        assert res.error_kind == "timeout"


def test_optimize_rejects_oversized_request_and_response() -> None:
    snap = _make_snapshot("x = df.copy()")
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    small_req_opt = CellOptimizer(OllamaClient(cfg), max_request_chars=100)
    res = small_req_opt.optimize(snap)
    assert res.ok is False
    assert res.error_kind == "request_too_large"

    try:
        parse_optimization_response(
            json.dumps({"title": "t", "alternative_code": "x = 1"}),
            snapshot_id=snap.snapshot_id,
            model="qwen2.5-coder:7b",
            max_response_chars=10,
        )
    except Exception as exc:
        assert "limit" in str(exc).lower()


def test_optimize_includes_required_outputs_in_prompt_and_context() -> None:
    df = pd.DataFrame({"a": [3, 1, 2]})
    ns = {"df": df}
    source = "result = df.sort_values('a')"
    report = Pipeline(tier=1).run(source, ns)
    snap = ContextBuilder().capture(report, assess(report), required_outputs=("result",))
    assert snap.required_outputs == ("result",)
    assert snap.to_prompt_dict()["required_outputs"] == ["result"]

    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    optimizer = CellOptimizer(OllamaClient(cfg))
    chat_payload = {
        "model": "qwen2.5-coder:7b",
        "message": {
            "role": "assistant",
            "content": json.dumps(
                {
                    "title": "Keep result",
                    "alternative_code": "result = df.sort_values('a')",
                    "rationale": ["No change"],
                    "assumptions": [],
                    "tradeoffs": [],
                }
            ),
        },
    }
    captured = {}

    def _fake_urlopen(req, timeout=None):
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResponse(chat_payload)

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        res = optimizer.optimize(snap)

    assert res.ok is True
    sys_msg = captured["body"]["messages"][0]["content"]
    user_msg = captured["body"]["messages"][1]["content"]
    assert "PRESERVE INPUT VARIABLES" in sys_msg
    assert "Existing kernel input variables" in user_msg
    assert "df (DataFrame" in user_msg
    assert "Required output variable(s) that MUST be assigned" in user_msg
    assert "result" in user_msg


def test_parse_strips_markdown_fences() -> None:
    raw = json.dumps(
        {
            "title": "Strip fences",
            "alternative_code": "```python\nresult = df.sort_values('a')\n```",
            "rationale": ["Clean"],
            "assumptions": [],
            "tradeoffs": [],
        }
    )
    parsed = parse_optimization_response(raw, snapshot_id="s1", model="m")
    assert parsed.alternative_code == "result = df.sort_values('a')"


def test_optimize_refuses_unclassifiable_source_without_calling_ollama() -> None:
    import dataclasses

    snap = dataclasses.replace(_make_snapshot(), source="result = out.sort_values(")
    optimizer = CellOptimizer(OllamaClient(OllamaConfig(enabled=True, model="qwen2.5-coder:7b")))
    with patch("urllib.request.urlopen") as mock_open:
        res = optimizer.optimize(snap)
    assert res.ok is False and res.error_kind == "classification_failed"
    assert "Output classification failed" in (res.error or "")
    mock_open.assert_not_called()
