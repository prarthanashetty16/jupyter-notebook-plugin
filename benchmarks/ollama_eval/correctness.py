"""Phase 6C: Isolated subprocess semantic correctness validation.

Executes original and AI-generated candidate cells in separate ``python -I`` child
processes with stripped environments and temporary working directories, then
performs type-aware output comparison (DataFrame, Series, ndarray, scalars,
exceptions, dtypes, index, column order, NaNs, and float tolerances).

Windows isolation limitations:
- Windows does not support POSIX ``fork``, ``resource.RLIMIT_*``, or Linux
  namespaces/seccomp.
- Subprocess execution with ``python -I``, stripped env vars, temp ``cwd``, and
  hard timeout is NOT a complete OS-level security sandbox.
"""

from __future__ import annotations

import ast
import ctypes
import json
import math
import os
import pickle
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from nexus.ai_validate import check_ast_safety

MAX_STDIO_BYTES = 65_536
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_RTOL = 1e-6
DEFAULT_ATOL = 1e-9

WINDOWS_ISOLATION_LIMITATIONS = (
    "Windows lacks POSIX fork/rlimit/namespaces; python -I + stripped env + temp cwd + "
    "timeout is a process isolation guard, NOT a complete security sandbox."
)

_SAFE_ENV_KEYS = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "LD_LIBRARY_PATH")
_REPO_ROOT = str(Path(__file__).resolve().parents[2])
_WORKER_PATH = Path(__file__).resolve().with_name("_worker.py")


class SemanticStatus(str, Enum):
    """Outcome of isolated semantic correctness validation."""

    SEMANTICALLY_EQUIVALENT = "SEMANTICALLY_EQUIVALENT"
    SEMANTIC_MISMATCH = "SEMANTIC_MISMATCH"
    EXECUTION_ERROR = "EXECUTION_ERROR"
    TIMEOUT = "TIMEOUT"
    ISOLATION_UNAVAILABLE = "ISOLATION_UNAVAILABLE"
    VALIDATION_INCONCLUSIVE = "VALIDATION_INCONCLUSIVE"


@dataclass(frozen=True, kw_only=True)
class SubprocessExecutionResult:
    """Structured result of running one cell in an isolated child process."""

    ok: bool
    timed_out: bool = False
    isolation_error: str | None = None
    exit_code: int | None = None
    elapsed_s: float = 0.0
    exc_type: str | None = None
    exc_msg: str | None = None
    has_output_var: bool = False
    output: Any = None
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True, kw_only=True)
class SemanticValidationResult:
    """Result of comparing original vs. candidate cell behavior on a benchmark input."""

    status: SemanticStatus
    reason: str
    workload_id: str
    size: str
    seed: int
    original_ok: bool
    candidate_ok: bool
    elapsed_s: float = 0.0
    isolation_note: str = WINDOWS_ISOLATION_LIMITATIONS


def check_isolation_available() -> tuple[bool, str | None]:
    """Fail-closed check that isolated subprocess execution can be established."""
    if not sys.executable or not Path(sys.executable).exists():
        return False, "Python executable not found for isolated subprocess"
    if not _WORKER_PATH.exists():
        return False, f"Worker script missing: {_WORKER_PATH}"
    if sys.platform == "win32":
        try:
            if ctypes.windll.shell32.IsUserAnAdmin():
                return (
                    False,
                    "Refusing to execute untrusted candidates with administrator privileges",
                )
        except Exception:
            pass
    elif hasattr(os, "geteuid") and os.geteuid() == 0:
        return False, "Refusing to execute untrusted candidates as root"
    return True, None


def build_restricted_env(temp_dir: Path) -> dict[str, str]:
    """Build a minimal environment stripped of credentials, tokens, and user config."""
    env: dict[str, str] = {
        "TEMP": str(temp_dir),
        "TMP": str(temp_dir),
        "HOME": str(temp_dir),
        "USERPROFILE": str(temp_dir),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for key in _SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def _check_candidate_safety(code: str) -> SubprocessExecutionResult | None:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return SubprocessExecutionResult(
            ok=False, exc_type="SyntaxError", exc_msg=f"line {exc.lineno}: {exc.msg}"
        )
    safety = check_ast_safety(tree)
    if not safety.safe:
        return SubprocessExecutionResult(
            ok=False,
            exc_type="SafetyPolicyError",
            exc_msg="; ".join(safety.violations),
        )
    return None


def _read_worker_payload(
    res_path: Path, out_path: Path, returncode: int, elapsed: float, stdout: str, stderr: str
) -> SubprocessExecutionResult:
    if not res_path.exists():
        return SubprocessExecutionResult(
            ok=False,
            exit_code=returncode,
            elapsed_s=elapsed,
            exc_type="SubprocessError",
            exc_msg="Worker exited without writing result summary",
            stdout=stdout,
            stderr=stderr,
        )
    try:
        summary = json.loads(res_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return SubprocessExecutionResult(
            ok=False,
            exit_code=returncode,
            elapsed_s=elapsed,
            exc_type="MalformedPayloadError",
            exc_msg=f"Invalid worker result JSON: {exc}",
            stdout=stdout,
            stderr=stderr,
        )

    output = None
    has_output_var = False
    if out_path.exists():
        try:
            with out_path.open("rb") as fh:
                payload = pickle.load(fh)
            output = payload.get("output")
            has_output_var = bool(payload.get("has_output_var"))
        except Exception as exc:
            return SubprocessExecutionResult(
                ok=False,
                exit_code=returncode,
                elapsed_s=elapsed,
                exc_type="MalformedPayloadError",
                exc_msg=f"Could not deserialize worker output: {exc}",
                stdout=stdout,
                stderr=stderr,
            )

    return SubprocessExecutionResult(
        ok=bool(summary.get("ok")),
        exit_code=returncode,
        elapsed_s=float(summary.get("elapsed_s", elapsed)),
        exc_type=summary.get("exc_type"),
        exc_msg=summary.get("exc_msg"),
        has_output_var=has_output_var,
        output=output,
        stdout=stdout,
        stderr=stderr,
    )


def run_cell_isolated(
    workload_id: str,
    code: str,
    *,
    size: str = "small",
    seed: int = 0,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    enforce_safety: bool = True,
) -> SubprocessExecutionResult:
    """Execute ``code`` in a ``python -I`` subprocess and capture its serialized output."""
    iso_ok, iso_err = check_isolation_available()
    if not iso_ok:
        return SubprocessExecutionResult(ok=False, isolation_error=iso_err)

    if enforce_safety:
        rejected = _check_candidate_safety(code)
        if rejected is not None:
            return rejected

    with tempfile.TemporaryDirectory(prefix="nexus_ol_iso_") as tmp:
        tmp_path = Path(tmp)
        job_path = tmp_path / "job.json"
        res_path = tmp_path / "result.json"
        out_path = tmp_path / "output.pkl"
        job_path.write_text(
            json.dumps(
                {
                    "mode": "correctness",
                    "repo_root": _REPO_ROOT,
                    "workload_id": workload_id,
                    "size": size,
                    "seed": seed,
                    "code": code,
                    "work_dir": str(tmp_path),
                    "result_path": str(res_path),
                    "output_path": str(out_path),
                }
            ),
            encoding="utf-8",
        )
        env = build_restricted_env(tmp_path)
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(_WORKER_PATH), str(job_path)],
                cwd=str(tmp_path),
                env=env,
                capture_output=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return SubprocessExecutionResult(
                ok=False,
                timed_out=True,
                elapsed_s=time.perf_counter() - t0,
                exc_type="TimeoutError",
                exc_msg=f"Execution exceeded {timeout_s:.1f}s timeout",
            )
        except OSError as exc:
            return SubprocessExecutionResult(
                ok=False,
                isolation_error=f"Failed to launch isolated subprocess: {exc}",
                elapsed_s=time.perf_counter() - t0,
            )

        stdout = proc.stdout[:MAX_STDIO_BYTES].decode("utf-8", errors="replace")
        stderr = proc.stderr[:MAX_STDIO_BYTES].decode("utf-8", errors="replace")
        return _read_worker_payload(
            res_path, out_path, proc.returncode, time.perf_counter() - t0, stdout, stderr
        )


def _compare_pandas(
    expected: pd.DataFrame | pd.Series, actual: pd.DataFrame | pd.Series, rtol: float, atol: float
) -> tuple[bool, str]:
    if expected.shape != actual.shape:
        return (
            False,
            f"{type(expected).__name__} shape mismatch: {expected.shape} vs {actual.shape}",
        )
    if isinstance(expected, pd.DataFrame) and isinstance(actual, pd.DataFrame):
        if list(expected.columns) != list(actual.columns):
            return False, "DataFrame column names or order mismatch"
        try:
            pd.testing.assert_frame_equal(
                expected,
                actual,
                check_dtype=True,
                check_index_type=True,
                check_column_type=True,
                check_exact=False,
                rtol=rtol,
                atol=atol,
            )
            return True, "DataFrames match within tolerance"
        except AssertionError as exc:
            return False, f"DataFrame mismatch: {str(exc).splitlines()[0]}"
    try:
        pd.testing.assert_series_equal(
            expected,
            actual,
            check_dtype=True,
            check_index_type=True,
            check_exact=False,
            rtol=rtol,
            atol=atol,
        )
        return True, "Series match within tolerance"
    except AssertionError as exc:
        return False, f"Series mismatch: {str(exc).splitlines()[0]}"


def _compare_ndarray(
    expected: np.ndarray, actual: np.ndarray, rtol: float, atol: float
) -> tuple[bool, str]:
    if expected.shape != actual.shape:
        return False, f"ndarray shape mismatch: {expected.shape} vs {actual.shape}"
    if expected.dtype != actual.dtype:
        return False, f"ndarray dtype mismatch: {expected.dtype} vs {actual.dtype}"
    if np.issubdtype(expected.dtype, np.inexact):
        if np.allclose(expected, actual, rtol=rtol, atol=atol, equal_nan=True):
            return True, "ndarrays match within float tolerance"
        return False, "ndarray floating-point values differ beyond tolerance"
    if np.array_equal(expected, actual, equal_nan=True):
        return True, "ndarrays match exactly"
    return False, "ndarray values differ"


def _compare_containers(
    expected: list[Any] | tuple[Any, ...] | dict[Any, Any],
    actual: list[Any] | tuple[Any, ...] | dict[Any, Any],
    rtol: float,
    atol: float,
) -> tuple[bool | None, str]:
    if isinstance(expected, list | tuple):
        if len(expected) != len(actual):
            return False, f"sequence length mismatch: {len(expected)} vs {len(actual)}"
        for i, (e_item, a_item) in enumerate(zip(expected, actual, strict=True)):
            eq, why = compare_outputs(e_item, a_item, rtol=rtol, atol=atol)
            if eq is not True:
                return eq, f"item {i}: {why}"
        return True, "sequences match"
    assert isinstance(expected, dict) and isinstance(actual, dict)
    if set(expected.keys()) != set(actual.keys()):
        return False, "dict keys mismatch"
    for k in expected:
        eq, why = compare_outputs(expected[k], actual[k], rtol=rtol, atol=atol)
        if eq is not True:
            return eq, f"key {k!r}: {why}"
    return True, "dicts match"


def compare_outputs(
    expected: Any,
    actual: Any,
    *,
    rtol: float = DEFAULT_RTOL,
    atol: float = DEFAULT_ATOL,
) -> tuple[bool | None, str]:
    """Type-aware comparison of two Python/pandas/NumPy outputs."""
    if type(expected) is not type(actual):
        return (
            False,
            f"type mismatch: expected {type(expected).__name__}, got {type(actual).__name__}",
        )
    if isinstance(expected, pd.DataFrame | pd.Series):
        return _compare_pandas(expected, actual, rtol, atol)
    if isinstance(expected, np.ndarray):
        return _compare_ndarray(expected, actual, rtol, atol)
    if expected is None or isinstance(expected, bool | str | bytes | int):
        ok = expected == actual
        return ok, "scalar match" if ok else f"scalar mismatch: {expected!r} vs {actual!r}"
    if isinstance(expected, float):
        if math.isnan(expected) and math.isnan(actual):
            return True, "both NaN"
        if math.isclose(expected, actual, rel_tol=rtol, abs_tol=atol):
            return True, "floats match within tolerance"
        return False, f"float mismatch: {expected!r} vs {actual!r}"
    if isinstance(expected, list | tuple | dict):
        return _compare_containers(expected, actual, rtol, atol)
    return None, f"unsupported comparison type: {type(expected).__name__}"


def _compare_exception_outcomes(
    orig: SubprocessExecutionResult,
    cand: SubprocessExecutionResult,
    workload_id: str,
    size: str,
    seed: int,
    elapsed_s: float,
) -> SemanticValidationResult:
    if orig.ok and not cand.ok:
        return SemanticValidationResult(
            status=SemanticStatus.EXECUTION_ERROR,
            reason=f"Candidate raised {cand.exc_type}: {cand.exc_msg}",
            workload_id=workload_id,
            size=size,
            seed=seed,
            original_ok=True,
            candidate_ok=False,
            elapsed_s=elapsed_s,
        )
    if not orig.ok and cand.ok:
        return SemanticValidationResult(
            status=SemanticStatus.SEMANTIC_MISMATCH,
            reason=f"Original raised {orig.exc_type}, but candidate succeeded",
            workload_id=workload_id,
            size=size,
            seed=seed,
            original_ok=False,
            candidate_ok=True,
            elapsed_s=elapsed_s,
        )
    if orig.exc_type == cand.exc_type:
        return SemanticValidationResult(
            status=SemanticStatus.SEMANTICALLY_EQUIVALENT,
            reason=f"Both raised {orig.exc_type}",
            workload_id=workload_id,
            size=size,
            seed=seed,
            original_ok=False,
            candidate_ok=False,
            elapsed_s=elapsed_s,
        )
    return SemanticValidationResult(
        status=SemanticStatus.SEMANTIC_MISMATCH,
        reason=f"Exception type mismatch: {orig.exc_type} vs {cand.exc_type}",
        workload_id=workload_id,
        size=size,
        seed=seed,
        original_ok=False,
        candidate_ok=False,
        elapsed_s=elapsed_s,
    )


def validate_semantic_equivalence(
    workload_id: str,
    original_code: str,
    candidate_code: str,
    *,
    size: str = "small",
    seed: int = 0,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    rtol: float = DEFAULT_RTOL,
    atol: float = DEFAULT_ATOL,
) -> SemanticValidationResult:
    """Run original and candidate cells in isolated subprocesses and compare behavior."""
    t0 = time.perf_counter()
    orig = run_cell_isolated(
        workload_id, original_code, size=size, seed=seed, timeout_s=timeout_s, enforce_safety=False
    )
    cand = (
        None
        if (orig.isolation_error or orig.timed_out)
        else run_cell_isolated(
            workload_id,
            candidate_code,
            size=size,
            seed=seed,
            timeout_s=timeout_s,
            enforce_safety=True,
        )
    )
    elapsed = time.perf_counter() - t0
    for role, res in (("Baseline", orig), ("Candidate", cand)):
        if res is None:
            continue
        if res.isolation_error:
            return SemanticValidationResult(
                status=SemanticStatus.ISOLATION_UNAVAILABLE,
                reason=res.isolation_error,
                workload_id=workload_id,
                size=size,
                seed=seed,
                original_ok=orig.ok,
                candidate_ok=bool(cand and cand.ok),
                elapsed_s=elapsed,
            )
        if res.timed_out:
            return SemanticValidationResult(
                status=SemanticStatus.TIMEOUT,
                reason=f"{role} timed out: {res.exc_msg}",
                workload_id=workload_id,
                size=size,
                seed=seed,
                original_ok=orig.ok,
                candidate_ok=bool(cand and cand.ok),
                elapsed_s=elapsed,
            )
    assert cand is not None
    if not orig.ok or not cand.ok:
        return _compare_exception_outcomes(orig, cand, workload_id, size, seed, elapsed)
    if not orig.has_output_var or not cand.has_output_var:
        return SemanticValidationResult(
            status=SemanticStatus.SEMANTIC_MISMATCH,
            reason="Expected output variable missing in cell namespace",
            workload_id=workload_id,
            size=size,
            seed=seed,
            original_ok=orig.ok,
            candidate_ok=cand.ok,
            elapsed_s=elapsed,
        )
    eq, why = compare_outputs(orig.output, cand.output, rtol=rtol, atol=atol)
    status = (
        SemanticStatus.VALIDATION_INCONCLUSIVE
        if eq is None
        else (SemanticStatus.SEMANTICALLY_EQUIVALENT if eq else SemanticStatus.SEMANTIC_MISMATCH)
    )
    return SemanticValidationResult(
        status=status,
        reason=why,
        workload_id=workload_id,
        size=size,
        seed=seed,
        original_ok=orig.ok,
        candidate_ok=cand.ok,
        elapsed_s=elapsed,
    )
