"""Phase 2 (demo readiness) DEVELOPMENT evaluation: RAM / time error metrics, risk alerts, AI candidates.

    python -m benchmarks.phase2_accuracy <results dir> --out <docs dir> [--candidates]

Everything here is IN-SAMPLE development evidence: the points are the dev split (``load_joined``
refuses protected cases and never reads ``sealed/`` or ``validation/``), the RAM range policy was
selected on dev data, and the time calibration (``calibration-v1.json``) was fit on dev points.
Nothing here is a held-out or generalisation claim.

Measured values follow the benchmark instrument (``nexus.measure``): a RAM actual below
32 MiB or a time actual below 100 ms is *censored* (the instrument does not trust it), and a point
whose repeats spread by more than 30% is *excluded*. Error metrics therefore use ``valid`` actuals
only, which is also how MAPE avoids dividing by tiny values. Time-bucket accuracy also uses the
censored-below-floor time medians, because "under 0.1 s" is itself a bucket.

Risk: ``benchmarks.risk_eval`` labels a point positive at a SIMULATED memory limit when its measured
footprint exceeds the limit. These are not real out-of-memory events. WARN and HIGH_RISK count as
alerts; UNKNOWN is reported as a no-answer rate, never as a class with ground truth.

``--candidates`` re-scores the stored Phase 7 Ollama candidates (``benchmarks/results/
ollama_phase7_*_medium``) with the static validator in three live configurations (before the
Phase 2 fix, after it, and the current rules that also block UNKNOWN_COVERAGE), against their
execution-based semantic verdicts (``benchmarks.ollama_eval.correctness``). Candidates are never
executed here.
"""

from __future__ import annotations

import argparse
import json
import math
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from benchmarks.evaluate import load_joined
from nexus.timebuckets import bucket_index

MIB = 2**20
INT_COLS = frozenset(
    {"tier", "n", "bucket_n", "limit_mb", "positives", "tp", "fp", "fn", "tn", "unknown",
     "ram_n", "time_n", "points", "candidates", "invalid", "invalid_rejected", "eligible"}
)  # fmt: skip
CANDIDATE_DIRS = ("ollama_phase7_qwen_medium", "ollama_phase7_llama_medium")


def regression(pred: pd.Series, act: pd.Series) -> dict[str, float]:
    """MAE, RMSE, MBE (pred - actual), MAPE, median APE, median signed % error."""
    err = pred - act
    ape = err.abs() / act
    return {
        "n": len(act),
        "mae": float(err.abs().mean()),
        "rmse": float(math.sqrt((err**2).mean())) if len(err) else math.nan,
        "mbe": float(err.mean()),
        "mape_pct": float(ape.mean() * 100),
        "median_ape_pct": float(ape.median() * 100),
        "median_signed_pct": float((err / act).median() * 100),
    }


def interval(lo: pd.Series, hi: pd.Series, act: pd.Series, ex: pd.Series) -> dict[str, float]:
    return {
        "coverage_pct": float(((lo <= act) & (act <= hi)).mean() * 100),
        "above_high_pct": float((act > hi).mean() * 100),
        "below_low_pct": float((act < lo).mean() * 100),
        "mean_rel_width": float(((hi - lo) / ex.where(ex > 0)).mean()),
    }


def ram_rows(df: pd.DataFrame) -> pd.DataFrame:
    d = df[df["has_estimate"] & (df["pred_status"] == "ok")]
    return d[(d["ram_class"] == "valid") & ~d["ram_lower_bound"].astype(bool)]


def time_rows(df: pd.DataFrame) -> pd.DataFrame:
    d = df[df["has_estimate"] & (df["pred_status"] == "ok")]
    return d[d["time_class"] == "valid"]


def bucket_rows(df: pd.DataFrame) -> pd.DataFrame:
    d = df[df["has_estimate"] & (df["pred_status"] == "ok") & df["time_value"].notna()]
    return d[d["time_class"].isin(["valid", "censored"])]


def ram_metrics(d: pd.DataFrame) -> dict[str, float]:
    if d.empty:
        return {"n": 0}
    a = d["ram_value"] / MIB
    out = regression(d["ram_expected"] / MIB, a)
    out.update(interval(d["ram_low"] / MIB, d["ram_high"] / MIB, a, d["ram_expected"] / MIB))
    return out


def time_metrics(d: pd.DataFrame) -> dict[str, float]:
    if d.empty:
        return {"n": 0}
    out = regression(d["time_expected"], d["time_value"])
    out.update(interval(d["time_low"], d["time_high"], d["time_value"], d["time_expected"]))
    return out


def bucket_metrics(d: pd.DataFrame) -> dict[str, float]:
    if d.empty:
        return {"bucket_n": 0}
    p = d["time_expected"].map(bucket_index)
    a = d["time_value"].map(bucket_index)
    return {
        "bucket_n": len(d),
        "bucket_exact_pct": float((p == a).mean() * 100),
        "bucket_within1_pct": float(((p - a).abs() <= 1).mean() * 100),
        "bucket_pred_faster_pct": float((p < a).mean() * 100),
        "bucket_pred_slower_pct": float((p > a).mean() * 100),
    }


def counts(df: pd.DataFrame, tier: int) -> dict[str, int]:
    d = df[df["tier"] == tier]
    ok = d[d["status"] == "ok"]
    return {
        "tier": tier,
        "actual_points": int(df["point_id"].nunique()),
        "ok_actuals": int((df.drop_duplicates("point_id")["status"] == "ok").sum()),
        "pred_ok": int((d["pred_status"] == "ok").sum()),
        "with_estimate": int(d["has_estimate"].sum()),
        "ram_valid": int((ok["ram_class"] == "valid").sum()),
        "ram_censored": int((ok["ram_class"] == "censored").sum()),
        "ram_excluded": int((ok["ram_class"] == "excluded").sum()),
        "time_valid": int((ok["time_class"] == "valid").sum()),
        "time_censored": int((ok["time_class"] == "censored").sum()),
        "time_excluded": int((ok["time_class"] == "excluded").sum()),
    }


def overhead(df: pd.DataFrame, tier: int) -> dict[str, float]:
    d = df[(df["tier"] == tier) & (df["pred_status"] == "ok")]
    out: dict[str, float] = {"tier": tier, "n": len(d)}
    for col in ("overhead_cold_s", "overhead_warm_s"):
        v = pd.to_numeric(d[col], errors="coerce").dropna() * 1000
        out[f"{col[:-2]}_median_ms"] = float(v.median()) if len(v) else math.nan
        out[f"{col[:-2]}_p90_ms"] = float(v.quantile(0.9)) if len(v) else math.nan
        out[f"{col[:-2]}_max_ms"] = float(v.max()) if len(v) else math.nan
    if "hard_deadline_fired" in d:
        fired = d["hard_deadline_fired"].astype(str).str.lower().eq("true")
        out["hard_deadline_fired_pct"] = float(fired.mean() * 100) if len(d) else math.nan
    return out


def per_op(df: pd.DataFrame, tier: int) -> pd.DataFrame:
    rows = []
    t = df[df["tier"] == tier]
    for op, g in t.groupby("op"):
        r, tm, b = (
            ram_metrics(ram_rows(g)),
            time_metrics(time_rows(g)),
            bucket_metrics(bucket_rows(g)),
        )
        rows.append(
            {
                "op": op,
                "ram_n": r.get("n", 0),
                "ram_median_ape_pct": r.get("median_ape_pct"),
                "ram_mape_pct": r.get("mape_pct"),
                "ram_mbe_mib": r.get("mbe"),
                "ram_coverage_pct": r.get("coverage_pct"),
                "time_n": tm.get("n", 0),
                "time_median_ape_pct": tm.get("median_ape_pct"),
                "time_coverage_pct": tm.get("coverage_pct"),
                "bucket_n": b.get("bucket_n", 0),
                "bucket_exact_pct": b.get("bucket_exact_pct"),
            }
        )
    return pd.DataFrame(rows)


def risk_section(df: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, Any]]:
    from benchmarks.risk_eval import evaluate as risk_evaluate

    res = risk_evaluate(df)
    per_limit = res["per_limit"].copy()

    def f1(p: float, r: float) -> float:
        return 2 * p * r / (p + r) if p == p and r == r and (p + r) > 0 else math.nan

    per_limit["f1"] = [
        f1(p, r) for p, r in zip(per_limit["precision"], per_limit["recall"], strict=True)
    ]
    per_limit["unknown_rate_pct"] = per_limit["unknown"] / per_limit["n"] * 100
    pooled = dict(res["pooled_all"])
    pooled["f1"] = f1(pooled["precision"], pooled["recall"])
    pooled["unknown_rate_pct"] = pooled["unknown"] / pooled["n"] * 100 if pooled["n"] else math.nan
    pooled["points"] = int(res["classified"]["point_id"].nunique())
    pooled["limits"] = sorted(int(x) for x in res["classified"]["limit_mb"].unique())
    classified = res["classified"]
    by_class = pd.crosstab(classified["risk"], classified["positive"]).rename(
        columns={True: "exceeds_limit", False: "fits"}
    )
    pooled["by_class"] = by_class
    return per_limit, pooled


def candidate_section() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Re-score stored Phase 7 candidates statically (never executed) in three configurations."""
    from benchmarks.ollama_eval.dataset import get_workload
    from nexus.ai_context import classify_outputs
    from nexus.ai_validate import ValidationStatus, validate_candidate
    from nexus.pipeline import Pipeline
    from nexus.risk import assess
    from nexus.session import _BLOCKING_VALIDATION_STATUSES

    pre_phase3 = _BLOCKING_VALIDATION_STATUSES - {ValidationStatus.UNKNOWN_COVERAGE}

    root = Path(__file__).resolve().parent / "results"
    pipe = Pipeline(tier=1)
    rows = []
    for name in CANDIDATE_DIRS:
        data = json.loads((root / name / "results.json").read_text(encoding="utf-8"))
        for w in data["workloads"]:
            code = w.get("candidate_code")
            if not w.get("generation_ok") or not code:
                continue
            spec = get_workload(w["workload_id"])
            with tempfile.TemporaryDirectory() as tmp:
                inputs = spec.build_inputs(size=w["size"], seed=w["seed"], work_dir=Path(tmp))
                ns = inputs.namespace
                report = pipe.run(w["original_source"], ns)
                risk = assess(report)
                required = tuple(classify_outputs(w["original_source"]).required)
                # (required outputs passed, blocking statuses) per live configuration
                configs = {
                    "before_fix": ((), pre_phase3),
                    "phase2": (required, pre_phase3),
                    "current": (required, _BLOCKING_VALIDATION_STATUSES),
                }
                row: dict[str, Any] = {
                    "model": w["model"],
                    "workload": w["workload_id"],
                    "semantic": w.get("semantic_status"),
                    "valid": w.get("semantic_status") == "SEMANTICALLY_EQUIVALENT",
                    "declared_output": spec.output_var,
                    "declared_output_assigned": spec.output_var in _stored_names(code),
                    "required_outputs_assigned": set(required) <= _stored_names(code),
                    "required_outputs": ",".join(required),
                }
                for cfg, (req, blocking) in configs.items():
                    v = validate_candidate(
                        code,
                        original_report=report,
                        original_risk=risk,
                        namespace=ns,
                        pipeline=pipe,
                        required_outputs=req,
                    )
                    eligible = (
                        v.syntax_ok
                        and v.safety.safe
                        and v.input_preservation.ok
                        and v.status not in blocking
                    )
                    row[f"{cfg}_status"] = v.status.value
                    row[f"{cfg}_eligible"] = bool(eligible)
                rows.append(row)
    detail = pd.DataFrame(rows)
    summary = []
    for cfg in ("before_fix", "phase2", "current"):
        e = detail[f"{cfg}_eligible"]
        inv, val = ~detail["valid"], detail["valid"]
        summary.append(
            {
                "configuration": cfg,
                "candidates": len(detail),
                "invalid": int(inv.sum()),
                "invalid_rejected": int((inv & ~e).sum()),
                "invalid_rejection_rate_pct": float((inv & ~e).sum() / inv.sum() * 100) if inv.any() else math.nan,
                "false_acceptance_rate_pct": float((inv & e).sum() / inv.sum() * 100) if inv.any() else math.nan,
                "false_rejection_rate_pct": float((val & ~e).sum() / val.sum() * 100) if val.any() else math.nan,
                "eligible": int(e.sum()),
            }
        )  # fmt: skip
    return detail, pd.DataFrame(summary)


def _stored_names(code: str) -> set[str]:
    import ast

    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return set()
    return {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }


def required_output_preservation(detail: pd.DataFrame) -> dict[str, Any]:
    """Candidates that assign the workload's declared output, and those that keep every output
    ``classify_outputs`` marks as required."""
    return {
        "candidates": len(detail),
        "declared_output_kept": int(detail["declared_output_assigned"].sum()),
        "required_kept": int(detail["required_outputs_assigned"].sum()),
    }


def calibration_overlap(results: Path) -> dict[str, Any]:
    """How many evaluated points are the very measurements the time calibration was fit on."""
    root = Path(__file__).resolve().parent.parent
    art = json.loads(
        (root / "src/nexus/calibration/calibration-v1.json").read_text(encoding="utf-8")
    )
    cal_dir = root / art["data"]["results"]
    mine = pd.read_csv(results / "actuals.csv", usecols=["point_id", "time_s_all"])
    out: dict[str, Any] = {
        "calibration_results": art["data"]["results"],
        "points": int(mine["point_id"].nunique()),
        "shared": 0,
        "identical_times": 0,
    }
    if (cal_dir / "actuals.csv").exists():
        cal = pd.read_csv(cal_dir / "actuals.csv", usecols=["point_id", "time_s_all"])
        m = mine.merge(cal, on="point_id", suffixes=("", "_cal"))
        out["shared"] = int(m["point_id"].nunique())
        out["identical_times"] = int((m["time_s_all"] == m["time_s_all_cal"]).sum())
    return out


def _md(df: pd.DataFrame, digits: int = 1) -> str:
    if df.empty:
        return "(no rows)\n"
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, float | np.floating):
                if v != v:
                    cells.append("n/a")
                elif c in INT_COLS:
                    cells.append(str(int(v)))
                else:
                    cells.append(f"{v:.{digits}f}")
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m benchmarks.phase2_accuracy")
    ap.add_argument("results", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--candidates", action="store_true")
    args = ap.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)

    df = load_joined(args.results)
    preds = pd.read_csv(args.results / "predictions.csv", usecols=lambda c: c in {"git_commit"})
    commits = sorted(preds["git_commit"].dropna().astype(str).unique())

    acc, cnt, ovh = [], [], []
    for tier in (0, 1):
        t = df[df["tier"] == tier]
        acc.append({"tier": tier, "metric": "RAM (MiB)", **ram_metrics(ram_rows(t))})
        acc.append(
            {"tier": tier, "metric": "time (s)", **time_metrics(time_rows(t)), **bucket_metrics(bucket_rows(t))}
        )  # fmt: skip
        cnt.append(counts(df, tier))
        ovh.append(overhead(df, tier))
    acc_df, cnt_df, ovh_df = pd.DataFrame(acc), pd.DataFrame(cnt), pd.DataFrame(ovh)
    op_df = per_op(df, 1)
    per_limit, pooled = risk_section(df)

    for name, frame in (("accuracy", acc_df), ("counts", cnt_df), ("overhead", ovh_df),
                        ("per_op_tier1", op_df), ("risk_per_limit", per_limit)):  # fmt: skip
        frame.to_csv(args.out / f"{name}.csv", index=False)

    overlap = calibration_overlap(args.results)
    ram_cols = ["tier", "n", "mae", "rmse", "mbe", "mape_pct", "median_ape_pct",
                "median_signed_pct", "coverage_pct", "mean_rel_width", "above_high_pct",
                "below_low_pct"]  # fmt: skip
    time_cols = ram_cols + ["bucket_n", "bucket_exact_pct", "bucket_within1_pct"]
    ram_tab = acc_df[acc_df["metric"] == "RAM (MiB)"][ram_cols]
    time_tab = acc_df[acc_df["metric"] == "time (s)"][[c for c in time_cols if c in acc_df]]
    risk_cols = ["limit_mb", "n", "positives", "tp", "fp", "fn", "tn", "precision", "recall",
                 "f1", "false_alarm", "unknown", "unknown_rate_pct"]  # fmt: skip
    cm = pd.DataFrame(
        [
            {
                "": "actual exceeds limit",
                "alert (WARN/HIGH)": pooled["tp"],
                "no alert": pooled["fn"],
            },
            {"": "actual fits", "alert (WARN/HIGH)": pooled["fp"], "no alert": pooled["tn"]},
        ]
    )
    by_class = pooled["by_class"].reset_index()

    md = [
        "# Phase 2 development evaluation (IN-SAMPLE)\n",
        f"Source: `{args.results.as_posix()}` (prediction-only rerun of the dev-v5 measurements; "
        f"prediction commit(s) {', '.join(commits)}). Dev split only; no held-out data was read. "
        "The RAM range policy and the time calibration were selected/fit on dev data, so every "
        "number below is in-sample development evidence, not a generalisation claim. One Windows "
        "laptop, mostly synthetic inputs, single-operation cells.\n",
        "**Time is evaluated on the calibration's own training data.** The time calibration "
        f"artifact was fit on `{overlap['calibration_results']}`; {overlap['shared']} of "
        f"{overlap['points']} points here share its point ids and {overlap['identical_times']} "
        "have byte-identical timing arrays (the same measurements). Some predictions reproduce "
        "a measured median exactly. Time accuracy below is therefore a training-fit figure and "
        "says nothing about unseen cells.\n",
        "The benchmark predicts WITHOUT the live hook's 250 ms budget, so the overhead table "
        "and the 0% hard-deadline rate do not describe the live hook's fallback behaviour.\n",
        "## Sample counts\n",
        _md(cnt_df, 0),
        "RAM/time error metrics use `valid` actuals only (RAM >= 32 MiB, time >= 100 ms, repeat "
        "spread <= 30%), so MAPE never divides by a value the instrument does not trust.\n",
        "## RAM (MiB; error = predicted expected - measured peak)\n",
        _md(ram_tab, 1),
        "Coverage = share of measured peaks inside the displayed [low, high] range.\n",
        "## Execution time (seconds)\n",
        _md(time_tab, 3),
        "Interval = [time_low, time_high]; the calibration targets 90% (alpha 0.1). Bucket "
        "accuracy = predicted vs measured order-of-magnitude bucket (the only time NEXUS shows), "
        "on valid plus below-floor measured times.\n",
        "## Per operation (Tier 1, the default)\n",
        _md(op_df, 1),
        "## Analysis overhead (prediction run, ms)\n",
        _md(ovh_df, 1),
        "## Risk classification (Tier 1; SIMULATED memory limits)\n",
        "A point is positive at limit L when its measured footprint (inputs + operation peak) "
        "exceeds L (`benchmarks.risk_eval`). These are simulated limits, not observed "
        "out-of-memory events. Alert = WARN or HIGH_RISK. Rows are (point, limit) pairs: the "
        f"same {pooled['points']} points appear once per limit ({pooled['limits']} MiB), so "
        "they are not independent.\n",
        "### Pooled confusion matrix (all limits)\n",
        _md(cm, 0),
        (
            f"Precision {pooled['precision']:.3f}, recall {pooled['recall']:.3f}, "
            f"F1 {pooled['f1']:.3f}, false-alarm rate {pooled['false_alarm']:.3f}, "
            f"UNKNOWN (no answer) {pooled['unknown']} of {pooled['n']} "
            f"({pooled['unknown_rate_pct']:.1f}%), counted as 'no alert' above.\n"
        ),
        "### Per limit\n",
        _md(per_limit[risk_cols], 3),
        "### Verdict class vs simulated outcome (no four-class ground truth exists)\n",
        _md(by_class, 0),
    ]

    if args.candidates:
        detail, summary = candidate_section()
        detail.to_csv(args.out / "candidates_detail.csv", index=False)
        summary.to_csv(args.out / "candidates_summary.csv", index=False)
        pres = required_output_preservation(detail)
        md += [
            "## AI candidate validation (stored Phase 7 candidates, re-scored statically)\n",
            f"{len(detail)} candidates (Qwen 2.5 Coder 7B and Llama 3.2 3B, medium workloads) with "
            "an execution-based semantic verdict from `benchmarks.ollama_eval.correctness` "
            "(isolated subprocess, output comparison). *Invalid* = not SEMANTICALLY_EQUIVALENT. "
            "Eligible = would be approvable. `before_fix` = the live path before Phase 2 (no "
            "required outputs passed; UNKNOWN_COVERAGE approvable); `phase2` = required outputs "
            "from `classify_outputs`; `current` = also blocks UNKNOWN_COVERAGE (Phase 3). "
            "Candidates were generated with the Phase 7 prompt. Very small sample: rates are "
            "descriptive only.\n",
            _md(summary, 1),
            f"Required-output preservation: {pres['declared_output_kept']} of {pres['candidates']} "
            "candidates assign the workload's declared output; "
            f"{pres['required_kept']} of {pres['candidates']} keep every output `classify_outputs` "
            "marks as required.\n",
            "### Per candidate\n",
            _md(detail, 1),
            "Static validation never proves semantic equivalence; only the execution-based check "
            "above does, and only for these inputs.\n",
        ]
    (args.out / "README.md").write_text("\n".join(md), encoding="utf-8")
    print((args.out / "README.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
