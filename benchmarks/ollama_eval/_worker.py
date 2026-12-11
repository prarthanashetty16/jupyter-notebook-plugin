"""Isolated child-process worker for Phase 6C correctness and Phase 6D measurement.

Executed via ``python -I`` in a temporary directory with a stripped environment.
Reads a job spec JSON file, materializes deterministic inputs (never from user
notebook state), runs the target code, records timing and memory readings, and
writes a structured result payload.
"""

from __future__ import annotations

import gc
import json
import pickle
import sys
import time
import traceback
from pathlib import Path
from typing import Any

# Ensure repo root is importable even under `python -I` when passed explicitly in job spec.
_JOB_PATH = Path(sys.argv[1])
_JOB = json.loads(_JOB_PATH.read_text(encoding="utf-8"))
_REPO_ROOT = _JOB.get("repo_root")
if isinstance(_REPO_ROOT, str) and _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from benchmarks.ollama_eval.dataset import get_workload  # noqa: E402
from nexus.measure import read_memory  # noqa: E402


def main() -> int:
    mode = _JOB["mode"]  # "correctness" or "measure"
    workload_id = _JOB["workload_id"]
    size = _JOB["size"]
    seed = int(_JOB["seed"])
    code = _JOB["code"]
    work_dir = Path(_JOB["work_dir"])
    result_path = Path(_JOB["result_path"])
    output_path = _JOB.get("output_path")

    spec = get_workload(workload_id)
    inputs = spec.build_inputs(size=size, seed=seed, work_dir=work_dir)
    ns: dict[str, Any] = dict(inputs.namespace)

    gc.collect()
    mem_before = read_memory()
    t0 = time.perf_counter()
    ok = True
    exc_type: str | None = None
    exc_msg: str | None = None
    tb_text: str | None = None
    try:
        exec(compile(code, f"<{workload_id}>", "exec"), ns)  # noqa: S102
    except Exception as exc:
        ok = False
        exc_type = type(exc).__name__
        exc_msg = str(exc)
        tb_text = traceback.format_exc(limit=5)
    elapsed_s = time.perf_counter() - t0
    mem_after = read_memory()

    if mode == "correctness" and output_path:
        payload: dict[str, Any] = {
            "ok": ok,
            "exc_type": exc_type,
            "exc_msg": exc_msg,
            "output": ns.get(spec.output_var) if ok else None,
            "has_output_var": spec.output_var in ns,
        }
        with Path(output_path).open("wb") as fh:
            pickle.dump(payload, fh, protocol=pickle.HIGHEST_PROTOCOL)

    summary = {
        "ok": ok,
        "elapsed_s": elapsed_s,
        "exc_type": exc_type,
        "exc_msg": exc_msg,
        "traceback": tb_text,
        "baseline_rss_bytes": mem_before.rss,
        "baseline_os_peak_bytes": mem_before.peak,
        "final_rss_bytes": mem_after.rss,
        "final_os_peak_bytes": mem_after.peak,
    }
    result_path.write_text(json.dumps(summary), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
