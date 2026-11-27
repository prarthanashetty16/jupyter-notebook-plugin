"""Tests for Phase 6B: reproducible Ollama optimization benchmark dataset."""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from benchmarks.ollama_eval.dataset import (
    PROMPT_VERSION,
    WORKLOADS,
    collect_environment_metadata,
    generate_candidate_for_workload,
    run_baseline_workload,
)
from nexus.ai_validate import ValidationStatus
from nexus.ollama_client import OllamaClient, OllamaConfig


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


def test_all_12_workloads_load_with_unique_ids_and_metadata() -> None:
    assert len(WORKLOADS) == 12
    ids = [w.workload_id for w in WORKLOADS]
    assert len(set(ids)) == 12
    for w in WORKLOADS:
        assert w.source.strip()
        assert w.description.strip()
        assert w.objective.strip()
        assert set(w.size_configs.keys()) == {"small", "medium", "large"}


def test_deterministic_generation_same_and_different_seeds(tmp_path: Path) -> None:
    for spec in WORKLOADS:
        in1 = spec.build_inputs(size="small", seed=42, work_dir=tmp_path)
        in2 = spec.build_inputs(size="small", seed=42, work_dir=tmp_path)
        in3 = spec.build_inputs(size="small", seed=99, work_dir=tmp_path)
        assert in1.input_summary == in2.input_summary
        for key, val1 in in1.namespace.items():
            val2 = in2.namespace[key]
            val3 = in3.namespace[key]
            if isinstance(val1, pd.DataFrame):
                pd.testing.assert_frame_equal(val1, val2)
                assert not val1.equals(val3)
            elif isinstance(val1, np.ndarray):
                np.testing.assert_array_equal(val1, val2)
                assert not np.array_equal(val1, val3)


def test_all_small_baseline_workloads_execute_cleanly(tmp_path: Path) -> None:
    for spec in WORKLOADS:
        rec, out = run_baseline_workload(spec, size="small", work_dir=tmp_path)
        assert rec.ok is True, f"{spec.workload_id} failed: {rec.error}"
        assert out is not None
        assert rec.output_kind == spec.expected_output_kind
        assert rec.environment is not None
        assert "pandas_version" in rec.environment
        assert "numpy_version" in rec.environment


def test_environment_metadata_complete() -> None:
    meta = collect_environment_metadata()
    for key in (
        "python_version",
        "os",
        "cpu_count_logical",
        "total_ram_bytes",
        "available_ram_bytes",
        "pandas_version",
        "numpy_version",
    ):
        assert key in meta and meta[key] is not None


def test_generation_handles_unavailable_ollama_and_invalid_candidates(tmp_path: Path) -> None:
    spec = WORKLOADS[0]

    # Ollama unavailable
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    with patch(
        "urllib.request.urlopen",
        side_effect=urllib.error.URLError(ConnectionRefusedError("refused")),
    ):
        rec = generate_candidate_for_workload(
            spec, size="small", work_dir=tmp_path, client=OllamaClient(cfg)
        )
    assert rec.generation_ok is False
    assert rec.optimization.error_kind == "connection"
    assert rec.validation is None
    assert rec.prompt_version == PROMPT_VERSION

    # Invalid candidate syntax retained as REJECTED
    bad_json = {
        "title": "Broken syntax",
        "alternative_code": "def broken(:",
        "rationale": ["test"],
        "assumptions": [],
        "tradeoffs": [],
    }
    chat_payload = {"model": "qwen2.5-coder:7b", "message": {"content": json.dumps(bad_json)}}
    with patch("urllib.request.urlopen", return_value=_FakeResponse(chat_payload)):
        rec2 = generate_candidate_for_workload(
            spec, size="small", work_dir=tmp_path, client=OllamaClient(cfg)
        )
    assert rec2.generation_ok is True
    assert rec2.validation is not None
    assert rec2.validation.status == ValidationStatus.REJECTED
