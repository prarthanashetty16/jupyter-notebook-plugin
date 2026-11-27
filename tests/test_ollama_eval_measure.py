"""Tests for Phase 6D: isolated peak RSS and execution-time measurement."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

from benchmarks.ollama_eval.dataset import get_workload
from benchmarks.ollama_eval.measure import measure_single_run, measure_workload


def test_measure_workload_repeated_runs_and_metadata() -> None:
    spec = get_workload("ol_numpy_sort")
    agg = measure_workload(
        spec.workload_id,
        spec.source,
        role="original",
        size="small",
        seed=spec.default_seed,
        warmup_runs=1,
        repetitions=2,
        enforce_safety=False,
    )
    assert agg.successful_runs == 2
    assert agg.failed_runs == 0
    assert agg.timed_out_runs == 0
    assert len(agg.runs) == 3  # 1 warmup + 2 measured
    assert agg.runs[0].warmup is True
    assert agg.median_time_s is not None and agg.median_time_s >= 0.0
    assert agg.min_time_s is not None and agg.max_time_s is not None
    assert agg.min_time_s <= agg.median_time_s <= agg.max_time_s
    assert agg.median_peak_rss_bytes is not None and agg.median_peak_rss_bytes > 0
    assert agg.median_baseline_rss_bytes is not None and agg.median_baseline_rss_bytes > 0
    assert "psutil" in agg.measurement_method
    assert "python_version" in agg.environment


def test_measure_timeout_and_cleanup() -> None:
    res = measure_single_run(
        "ol_numpy_sort",
        "while True:\n    pass",
        size="small",
        seed=109,
        timeout_s=0.4,
        enforce_safety=True,
    )
    assert res.status == "timeout"
    assert res.execution_time_s is None


def test_measure_failed_and_unsafe_candidates() -> None:
    res_err = measure_single_run(
        "ol_numpy_sort",
        "raise RuntimeError('boom')",
        size="small",
        seed=109,
        enforce_safety=True,
    )
    assert res_err.status == "error"
    assert "RuntimeError" in (res_err.error or "")

    res_unsafe = measure_single_run(
        "ol_numpy_sort",
        "import os\nos.system('echo hi')",
        size="small",
        seed=109,
        enforce_safety=True,
    )
    assert res_unsafe.status == "error"
    assert "Safety policy violation" in (res_unsafe.error or "")


def test_measure_unavailable_isolation_and_missing_worker_output() -> None:
    with patch(
        "benchmarks.ollama_eval.measure.check_isolation_available",
        return_value=(False, "no isolation"),
    ):
        res = measure_single_run("ol_numpy_sort", "result = np.sort(arr)")
    assert res.status == "isolation_unavailable"

    class _FakePopen:
        pid = 999999
        returncode = 0
        stderr = None

        def poll(self) -> int:
            return 0

        def kill(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

    with patch("subprocess.Popen", return_value=_FakePopen()):
        res2 = measure_single_run("ol_numpy_sort", "result = np.sort(arr)")
    assert res2.status == "error"
    assert "result.json" in (res2.error or "")

    with patch("subprocess.Popen", side_effect=OSError("spawn failed")):
        res3 = measure_single_run("ol_numpy_sort", "result = np.sort(arr)")
    assert res3.status == "isolation_unavailable"
    assert subprocess.TimeoutExpired is not None
