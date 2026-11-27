"""Tests for Phase 6F: CSV/JSON/Markdown report generation and CLI pipeline."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from unittest.mock import patch

from benchmarks.ollama_eval.report import REPORT_SCHEMA_VERSION
from benchmarks.ollama_eval.run import main as run_cli
from benchmarks.ollama_eval.run import run_evaluation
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


def test_end_to_end_evaluation_pipeline_with_mocked_ollama_generates_reports(
    tmp_path: Path,
) -> None:
    cfg = OllamaConfig(enabled=True, model="qwen2.5-coder:7b")
    model_json = {
        "title": "Remove redundant array copy before np.sort",
        "alternative_code": "result = np.sort(arr)",
        "rationale": ["np.sort already returns a new sorted array."],
        "assumptions": ["arr is a 1D ndarray."],
        "tradeoffs": [],
    }
    chat_payload = {
        "model": "qwen2.5-coder:7b",
        "message": {"role": "assistant", "content": json.dumps(model_json)},
    }

    with patch("urllib.request.urlopen", return_value=_FakeResponse(chat_payload)):
        rows, summary = run_evaluation(
            workload_ids=["ol_numpy_sort"],
            size="small",
            warmup_runs=0,
            repetitions=1,
            out_dir=tmp_path,
            use_ollama=True,
            client=OllamaClient(cfg),
        )

    assert len(rows) == 1
    assert summary.total_workloads == 1
    assert summary.semantically_equivalent_count == 1

    csv_path = tmp_path / "results.csv"
    json_path = tmp_path / "results.json"
    md_path = tmp_path / "report.md"
    assert csv_path.exists()
    assert json_path.exists()
    assert md_path.exists()

    with csv_path.open("r", encoding="utf-8") as fh:
        csv_rows = list(csv.DictReader(fh))
    assert len(csv_rows) == 1
    assert csv_rows[0]["workload_id"] == "ol_numpy_sort"
    assert csv_rows[0]["semantic_status"] == "SEMANTICALLY_EQUIVALENT"

    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["schema_version"] == REPORT_SCHEMA_VERSION
    assert parsed["summary"]["total_workloads"] == 1
    assert parsed["workloads"][0]["original_source"] == "result = np.sort(arr.copy())"
    assert parsed["workloads"][0]["candidate_code"] == "result = np.sort(arr)"
    assert parsed["workloads"][0]["candidate_title"] == "Remove redundant array copy before np.sort"

    md_text = md_path.read_text(encoding="utf-8")
    assert "NEXUS Phase 6 Ollama Optimization Evaluation Report" in md_text
    assert "`ol_numpy_sort`" in md_text


def test_cli_no_ollama_mode_runs_cleanly(tmp_path: Path) -> None:
    rc = run_cli(
        [
            "--workloads",
            "ol_numpy_sort",
            "--size",
            "small",
            "--warmup",
            "0",
            "--reps",
            "1",
            "--out",
            str(tmp_path),
            "--no-ollama",
        ]
    )
    assert rc == 0
    assert (tmp_path / "results.csv").exists()
    assert (tmp_path / "results.json").exists()
    assert (tmp_path / "report.md").exists()
    parsed = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert parsed["workloads"][0]["original_source"] == "result = np.sort(arr.copy())"
    assert parsed["workloads"][0]["candidate_code"] is None
