"""Phase 6D: Isolated peak RSS and execution-time measurement.

Runs original and candidate cells in separate ``python -I`` subprocesses with
identical inputs, sampling child RSS via ``psutil`` at a configurable interval and
recording monotonic wall-clock execution time around the cell body (excluding
subprocess startup and Ollama generation latency).

Sampling limitation:
- Interval-based RSS sampling (default 10 ms) can miss short-lived memory spikes
  between polls; OS peak counters include process startup/setup. Measurements are
  therefore reported as sampled/observed peak RSS, never exact true peak memory.
"""

from __future__ import annotations

import ast
import json
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

from benchmarks.ollama_eval.correctness import (
    _REPO_ROOT,
    _WORKER_PATH,
    build_restricted_env,
    check_isolation_available,
)
from benchmarks.ollama_eval.dataset import collect_environment_metadata
from nexus.ai_validate import check_ast_safety

DEFAULT_SAMPLE_INTERVAL_S = 0.002
DEFAULT_TIMEOUT_S = 60.0

SAMPLING_LIMITATION_NOTE = (
    "Peak RSS is measured via interval-based psutil sampling (default 2 ms) combined with child OS peak "
    "counters; short-lived spikes between polls may be missed, and Windows OS peak_wset includes "
    "process setup (~80 MB Python/pandas baseline). Reported figures are observed peak RSS, not exact allocation peaks."
)


@dataclass(frozen=True, kw_only=True)
class SingleRunMeasurement:
    """Resource measurement for one isolated subprocess execution."""

    run_index: int
    warmup: bool
    status: str  # "ok" | "error" | "timeout" | "memory_limit" | "isolation_unavailable"
    exit_code: int | None = None
    execution_time_s: float | None = None
    baseline_rss_bytes: int | None = None
    final_rss_bytes: int | None = None
    peak_rss_bytes: int | None = None
    incremental_peak_rss_bytes: int | None = None
    error: str | None = None


@dataclass(frozen=True, kw_only=True)
class AggregatedMeasurement:
    """Aggregated resource measurements across non-warmup repetitions."""

    workload_id: str
    role: str  # "original" | "candidate"
    size: str
    seed: int
    warmup_runs: int
    repetitions: int
    successful_runs: int
    failed_runs: int
    timed_out_runs: int
    median_time_s: float | None
    min_time_s: float | None
    max_time_s: float | None
    mean_time_s: float | None
    std_time_s: float | None
    median_peak_rss_bytes: int | None
    max_peak_rss_bytes: int | None
    median_incremental_rss_bytes: int | None
    median_baseline_rss_bytes: int | None = None
    measurement_method: str
    sampling_interval_s: float
    sampling_limitation: str
    runs: tuple[SingleRunMeasurement, ...]
    environment: dict[str, object]


def _terminate_process_tree(proc: subprocess.Popen[bytes]) -> None:
    try:
        ps_proc = psutil.Process(proc.pid)
        for child in ps_proc.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
    except psutil.Error:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        pass


def _check_measure_safety(code: str, run_index: int, warmup: bool) -> SingleRunMeasurement | None:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return SingleRunMeasurement(
            run_index=run_index,
            warmup=warmup,
            status="error",
            error=f"SyntaxError at line {exc.lineno}: {exc.msg}",
        )
    safety = check_ast_safety(tree)
    if not safety.safe:
        return SingleRunMeasurement(
            run_index=run_index,
            warmup=warmup,
            status="error",
            error=f"Safety policy violation: {'; '.join(safety.violations)}",
        )
    return None


def _poll_child_rss(
    proc: subprocess.Popen[bytes],
    timeout_s: float,
    sample_interval_s: float,
    memory_limit_bytes: int | None,
) -> tuple[int, bool, bool]:
    sampled_peak_rss = 0
    timed_out = False
    mem_exceeded = False
    t_start = time.monotonic()
    try:
        ps_proc: psutil.Process | None = psutil.Process(proc.pid)
    except psutil.Error:
        ps_proc = None

    while proc.poll() is None:
        if ps_proc is not None:
            try:
                rss = int(ps_proc.memory_info().rss)
                sampled_peak_rss = max(sampled_peak_rss, rss)
                if memory_limit_bytes is not None and rss > memory_limit_bytes:
                    mem_exceeded = True
                    _terminate_process_tree(proc)
                    break
            except psutil.Error:
                pass
        if (time.monotonic() - t_start) > timeout_s:
            timed_out = True
            _terminate_process_tree(proc)
            break
        time.sleep(sample_interval_s)

    if proc.poll() is None:
        _terminate_process_tree(proc)
    return sampled_peak_rss, timed_out, mem_exceeded


def _build_measurement(
    res_path: Path, returncode: int | None, sampled_peak_rss: int, run_index: int, warmup: bool
) -> SingleRunMeasurement:
    if not res_path.exists():
        return SingleRunMeasurement(
            run_index=run_index,
            warmup=warmup,
            status="error",
            exit_code=returncode,
            peak_rss_bytes=sampled_peak_rss or None,
            error="Worker exited without writing result.json",
        )
    try:
        summary = json.loads(res_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return SingleRunMeasurement(
            run_index=run_index,
            warmup=warmup,
            status="error",
            exit_code=returncode,
            peak_rss_bytes=sampled_peak_rss or None,
            error=f"Invalid worker JSON: {exc}",
        )
    if not summary.get("ok"):
        return SingleRunMeasurement(
            run_index=run_index,
            warmup=warmup,
            status="error",
            exit_code=returncode,
            execution_time_s=summary.get("elapsed_s"),
            baseline_rss_bytes=summary.get("baseline_rss_bytes"),
            final_rss_bytes=summary.get("final_rss_bytes"),
            peak_rss_bytes=sampled_peak_rss or summary.get("final_os_peak_bytes"),
            error=f"{summary.get('exc_type')}: {summary.get('exc_msg')}",
        )
    baseline = summary.get("baseline_rss_bytes")
    final_rss = summary.get("final_rss_bytes")
    os_peak = summary.get("final_os_peak_bytes")
    candidates = [
        x for x in (sampled_peak_rss, os_peak, baseline, final_rss) if isinstance(x, int) and x > 0
    ]
    peak = max(candidates) if candidates else None
    inc = max(0, peak - baseline) if (peak is not None and isinstance(baseline, int)) else None
    return SingleRunMeasurement(
        run_index=run_index,
        warmup=warmup,
        status="ok",
        exit_code=returncode if returncode is not None else 0,
        execution_time_s=float(summary["elapsed_s"]),
        baseline_rss_bytes=baseline,
        final_rss_bytes=final_rss,
        peak_rss_bytes=peak,
        incremental_peak_rss_bytes=inc,
    )


def measure_single_run(
    workload_id: str,
    code: str,
    *,
    size: str = "small",
    seed: int = 0,
    run_index: int = 0,
    warmup: bool = False,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    sample_interval_s: float = DEFAULT_SAMPLE_INTERVAL_S,
    memory_limit_bytes: int | None = None,
    enforce_safety: bool = True,
) -> SingleRunMeasurement:
    """Execute ``code`` once in an isolated ``python -I`` subprocess and sample RSS."""
    iso_ok, iso_err = check_isolation_available()
    if not iso_ok:
        return SingleRunMeasurement(
            run_index=run_index, warmup=warmup, status="isolation_unavailable", error=iso_err
        )
    if enforce_safety:
        rejected = _check_measure_safety(code, run_index, warmup)
        if rejected is not None:
            return rejected

    with tempfile.TemporaryDirectory(prefix="nexus_ol_meas_") as tmp:
        tmp_path = Path(tmp)
        job_path = tmp_path / "job.json"
        res_path = tmp_path / "result.json"
        job_path.write_text(
            json.dumps(
                {
                    "mode": "measure",
                    "repo_root": _REPO_ROOT,
                    "workload_id": workload_id,
                    "size": size,
                    "seed": seed,
                    "code": code,
                    "work_dir": str(tmp_path),
                    "result_path": str(res_path),
                }
            ),
            encoding="utf-8",
        )
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                [sys.executable, "-I", str(_WORKER_PATH), str(job_path)],
                cwd=str(tmp_path),
                env=build_restricted_env(tmp_path),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            sampled_peak_rss, timed_out, mem_exceeded = _poll_child_rss(
                proc, timeout_s, sample_interval_s, memory_limit_bytes
            )
        except OSError as exc:
            return SingleRunMeasurement(
                run_index=run_index,
                warmup=warmup,
                status="isolation_unavailable",
                error=f"Subprocess launch failed: {exc}",
            )
        finally:
            if proc is not None and proc.stderr is not None:
                try:
                    proc.stderr.close()
                except OSError:
                    pass

        if timed_out:
            return SingleRunMeasurement(
                run_index=run_index,
                warmup=warmup,
                status="timeout",
                peak_rss_bytes=sampled_peak_rss or None,
                error=f"Exceeded {timeout_s:.1f}s timeout",
            )
        if mem_exceeded:
            return SingleRunMeasurement(
                run_index=run_index,
                warmup=warmup,
                status="memory_limit",
                peak_rss_bytes=sampled_peak_rss or None,
                error=f"Exceeded {memory_limit_bytes} byte memory limit",
            )
        return _build_measurement(res_path, proc.returncode, sampled_peak_rss, run_index, warmup)


def measure_workload(
    workload_id: str,
    code: str,
    *,
    role: str = "original",
    size: str = "small",
    seed: int = 0,
    warmup_runs: int = 1,
    repetitions: int = 3,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    sample_interval_s: float = DEFAULT_SAMPLE_INTERVAL_S,
    memory_limit_bytes: int | None = None,
    enforce_safety: bool = True,
) -> AggregatedMeasurement:
    """Run warm-ups and repeated isolated measurements and aggregate median/variability."""
    all_runs: list[SingleRunMeasurement] = []
    for i in range(warmup_runs):
        all_runs.append(
            measure_single_run(
                workload_id,
                code,
                size=size,
                seed=seed,
                run_index=i,
                warmup=True,
                timeout_s=timeout_s,
                sample_interval_s=sample_interval_s,
                memory_limit_bytes=memory_limit_bytes,
                enforce_safety=enforce_safety,
            )
        )

    measured_runs: list[SingleRunMeasurement] = []
    for i in range(repetitions):
        run = measure_single_run(
            workload_id,
            code,
            size=size,
            seed=seed,
            run_index=i,
            warmup=False,
            timeout_s=timeout_s,
            sample_interval_s=sample_interval_s,
            memory_limit_bytes=memory_limit_bytes,
            enforce_safety=enforce_safety,
        )
        all_runs.append(run)
        measured_runs.append(run)

    ok_runs = [r for r in measured_runs if r.status == "ok"]
    timed_out = sum(1 for r in measured_runs if r.status == "timeout")
    failed = len(measured_runs) - len(ok_runs)

    times = [r.execution_time_s for r in ok_runs if r.execution_time_s is not None]
    peaks = [r.peak_rss_bytes for r in ok_runs if r.peak_rss_bytes is not None]
    incs = [
        r.incremental_peak_rss_bytes for r in ok_runs if r.incremental_peak_rss_bytes is not None
    ]
    baselines = [r.baseline_rss_bytes for r in ok_runs if r.baseline_rss_bytes is not None]

    return AggregatedMeasurement(
        workload_id=workload_id,
        role=role,
        size=size,
        seed=seed,
        warmup_runs=warmup_runs,
        repetitions=repetitions,
        successful_runs=len(ok_runs),
        failed_runs=failed,
        timed_out_runs=timed_out,
        median_time_s=statistics.median(times) if times else None,
        min_time_s=min(times) if times else None,
        max_time_s=max(times) if times else None,
        mean_time_s=statistics.mean(times) if times else None,
        std_time_s=statistics.stdev(times)
        if len(times) >= 2
        else (0.0 if len(times) == 1 else None),
        median_peak_rss_bytes=int(statistics.median(peaks)) if peaks else None,
        max_peak_rss_bytes=max(peaks) if peaks else None,
        median_incremental_rss_bytes=int(statistics.median(incs)) if incs else None,
        median_baseline_rss_bytes=int(statistics.median(baselines)) if baselines else None,
        measurement_method="psutil_interval_sampling+os_peak",
        sampling_interval_s=sample_interval_s,
        sampling_limitation=SAMPLING_LIMITATION_NOTE,
        runs=tuple(all_runs),
        environment=collect_environment_metadata(),
    )
