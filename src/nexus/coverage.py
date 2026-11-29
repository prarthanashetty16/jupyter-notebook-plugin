"""Per-operation coverage of a ``CellReport``: which detected operations got an estimate and why not.

The frozen pipeline drops a model's ``NoEstimateError`` reason after logging it at debug level, so a
partially covered cell used to say only "no estimate". This module reconstructs the reason after the
fact, without changing any estimate: deferred operations carry their recorded deferral reason, an
operation without a matching model says so, and a declining model is asked again at Tier 0 (cheap,
side-effect free) for its reason. Display only; risk classes never depend on it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Any

from nexus.analyzer import DetectedOp
from nexus.models.base import NoEstimateError

log = logging.getLogger("nexus")

MAX_REASON_CHARS = 160


class CoverageStatus(str, Enum):
    """Why a detected operation does or does not contribute to the cell estimate."""

    ESTIMATED = "estimated"  # a model produced a valid estimate
    DEFERRED = "deferred"  # NEXUS knows the operation and deliberately does not model it
    NO_MODEL = "no_model"  # detected, but no registered estimator matches it
    DECLINED = "declined"  # a model matched but could not responsibly estimate these inputs
    UNKNOWN_INPUT = "unknown_input"  # uses a value whose shape is unknown before execution


@dataclass(frozen=True, kw_only=True)
class OpCoverage:
    """Coverage of one detected operation."""

    op: DetectedOp
    status: CoverageStatus
    model: str | None = None
    reason: str | None = None

    @property
    def estimated(self) -> bool:
        return self.status == CoverageStatus.ESTIMATED

    def describe(self) -> str:
        """``line 3: describe() - deferred: <reason>`` (one line, plain text)."""
        head = f"line {self.op.lineno}: {self.op.name}()"
        if self.estimated:
            return f"{head} - estimated by {self.model}"
        why = f": {self.reason}" if self.reason else ""
        return f"{head} - {self.status.value.replace('_', ' ')}{why}"


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_REASON_CHARS else text[: MAX_REASON_CHARS - 3] + "..."


def _declined_reason(models: list[Any], op: DetectedOp, report: Any) -> str:
    for model in models:
        try:
            features = model.features(op, report.inspection)
            model.estimate(features, 0)
        except NoEstimateError as why:
            return _short(f"{model.name}: {why}")
        except Exception as exc:  # a model bug must not break the display
            log.debug("nexus: coverage probe of %s failed", model.name, exc_info=True)
            return _short(f"{model.name}: estimate failed ({type(exc).__name__})")
    return "the model's estimate was rejected during analysis (statistics guard or time budget)"


def op_coverage(report: Any, registry: Any = None) -> list[OpCoverage]:
    """Coverage of every detected operation in ``report`` (never raises; [] on internal error)."""
    try:
        return _op_coverage(report, registry)
    except Exception:
        log.debug("nexus: coverage analysis failed", exc_info=True)
        return []


def _op_coverage(report: Any, registry: Any) -> list[OpCoverage]:
    from nexus.deferred import reason as deferred_reason

    if registry is None:
        from nexus.models.builtin import load_builtin_models
        from nexus.registry import default_registry

        load_builtin_models()
        registry = default_registry

    by_op = {id(item.op): item for item in report.estimates}
    known = set(report.inspection.variables) | set(report.inspection.files)
    out: list[OpCoverage] = []
    for op in report.ops:
        item = by_op.get(id(op))
        if item is not None:
            out.append(OpCoverage(op=op, status=CoverageStatus.ESTIMATED, model=item.model))
            continue
        deferred = deferred_reason(op)
        if deferred:
            out.append(OpCoverage(op=op, status=CoverageStatus.DEFERRED, reason=deferred))
            continue
        models = registry.find(op)
        if not models:
            out.append(
                OpCoverage(
                    op=op,
                    status=CoverageStatus.NO_MODEL,
                    reason="no estimator is registered for this operation",
                )
            )
            continue
        missing = [v for v in op.variables if v not in known]
        if missing:
            out.append(
                OpCoverage(
                    op=op,
                    status=CoverageStatus.UNKNOWN_INPUT,
                    model=models[0].name,
                    reason=(
                        f"uses {', '.join(missing)}, which is not in the kernel yet or was "
                        "created earlier in this cell with an unknown shape"
                    ),
                )
            )
            continue
        out.append(
            OpCoverage(
                op=op,
                status=CoverageStatus.DECLINED,
                model=models[0].name,
                reason=_declined_reason(models, op, report),
            )
        )
    return out


def rejected_statistics(report: Any) -> list[str]:
    """One warning per estimate whose Tier 1 statistics the sanity guard rejected.

    The frozen guard keeps the Tier 0 estimate when Tier 1 lands far outside Tier 0's range. That
    is the right call for a noisy statistic, but for a fan-out join the statistics can be right and
    the Tier 0 prior wrong by orders of magnitude (a many-to-many merge: Tier 1 ~443M output rows,
    Tier 0 prior at most 4x the input). The estimate is not changed here; the user is told that the
    shown figure contradicts the data statistics, so an OK verdict is not taken at face value.
    """
    out: list[str] = []
    for item in getattr(report, "estimates", None) or []:
        note = getattr(item.estimate, "note", None) or ""
        if "Tier 1 rejected" not in note:
            continue
        rows = (item.features or {}).get("out_rows")
        n_in = max(
            (
                int(d.shape[0])
                for v in item.op.variables
                if (d := report.inspection.variables.get(v)) is not None and getattr(d, "shape", ())
            ),
            default=0,
        )
        detail = ""
        if (
            isinstance(rows, (tuple, list))
            and len(rows) == 3
            and (item.features or {}).get("out_rows_source") == "tier1"
        ):
            detail = f"; its key statistics expect about {rows[1]:,.0f} output rows"
            if n_in:
                detail += f" from {n_in:,} input rows"
        out.append(
            f"{item.op.name} (line {item.op.lineno}): Tier 1 statistics were rejected by the "
            f"sanity guard{detail}. The estimate shown is the Tier 0 prior and may be far too low."
        )
    return out


def time_unavailable_reason(report: Any, risk: Any) -> str | None:
    """Why the predicted time is not shown, or None when it is shown."""
    if report is None or not getattr(report, "ops", None):
        return "no known operation in this cell"
    if not report.estimates:
        return "no operation of this cell has an estimate"
    if risk is not None and risk.partial:
        return "not all operations are covered, so the cell's total time is unknown"
    if risk is not None and not risk.time_bucket:
        return "the covered models gave no time estimate"
    return None
