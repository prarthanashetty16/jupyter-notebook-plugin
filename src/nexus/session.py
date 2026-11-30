
"""Per-shell session: hook bodies with strict fail-safe behaviour and a re-entrancy guard."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from nexus.ai_context import CellContextSnapshot, hash_source
from nexus.ai_optimize import OptimizationResult
from nexus.ai_validate import (
    CandidateValidationResult,
    CellEstimateSummary,
    ValidationStatus,
)
from nexus.coverage import OpCoverage, op_coverage, rejected_statistics
from nexus.failsafe import Deadline, run_with_timeout
from nexus.pipeline import CellReport, Pipeline
from nexus.render import fallback_notes, format_report
from nexus.risk import RiskClass, RiskReport, assess
from nexus.suggestions.format import describe_all
from nexus.triggers import Opportunity, TriggerConfig
from nexus.triggers import evaluate as evaluate_triggers
from nexus.ui.views import (
    ExecutionHistoryEntry,
    NexusView,
    history_entry_from_report,
    render_dashboard_html,
    render_risk_html,
)

log = logging.getLogger("nexus")

DEFAULT_BUDGET_S = 0.25
DEFAULT_TIER = 1  # Phase 6c: statistics on by default; Tier 2 dry runs are opt-in (%nexus tier 2)
_GRACE_S = 0.05
MAX_HISTORY = 20


class OptimizationLifecycleStatus(str, Enum):
    """Lifecycle state of a retained AI optimization attempt (never implies execution)."""

    READY = "READY"
    FAILED = "FAILED"
    STALE = "STALE"


_BLOCKING_VALIDATION_STATUSES = frozenset(
    {
        ValidationStatus.REJECTED,
        ValidationStatus.INPUT_REASSIGNMENT,
        ValidationStatus.INPUT_DATA_REPLACEMENT,
        ValidationStatus.MISSING_REQUIRED_OUTPUT,
        # Static checks passed but NEXUS could not compare resources for the whole cell: the
        # candidate is unverified, so it is shown for review but never approvable or insertable.
        ValidationStatus.UNKNOWN_COVERAGE,
    }
)

_BLOCK_REASONS = {
    ValidationStatus.UNKNOWN_COVERAGE: (
        "resource comparison incomplete: NEXUS cannot estimate every operation of the "
        "original or the candidate, so the candidate is unverified"
    ),
}


@dataclass(frozen=True, kw_only=True)
class OptimizationRecord:
    """Retained session state for one ``%nexus optimize`` attempt (predicted metrics only)."""

    original_source: str
    candidate_code: str | None
    snapshot: CellContextSnapshot
    source_hash: str
    cell_seq: int
    snapshot_id: str
    optimization: OptimizationResult
    validation: CandidateValidationResult | None
    original_summary: CellEstimateSummary | None = None
    candidate_summary: CellEstimateSummary | None = None
    created_at: float
    status: OptimizationLifecycleStatus
    invalidated: bool = False

    def is_stale(
        self,
        *,
        current_source: str | None = None,
        current_cell_seq: int | None = None,
        current_snapshot_id: str | None = None,
    ) -> bool:
        """True if this record is invalidated or no longer matches the current cell."""
        if self.invalidated or self.status == OptimizationLifecycleStatus.STALE:
            return True

        return self.snapshot.is_stale(
            current_source=current_source,
            current_cell_seq=current_cell_seq,
            current_snapshot_id=current_snapshot_id,
        )

    def lifecycle_status(
        self,
        *,
        current_source: str | None = None,
        current_cell_seq: int | None = None,
        current_snapshot_id: str | None = None,
    ) -> OptimizationLifecycleStatus:
        """Effective lifecycle status considering current session state."""
        if self.is_stale(
            current_source=current_source,
            current_cell_seq=current_cell_seq,
            current_snapshot_id=current_snapshot_id,
        ):
            return OptimizationLifecycleStatus.STALE

        return self.status

    def is_eligible_for_approval(
        self,
        *,
        current_source: str | None = None,
        current_cell_seq: int | None = None,
        current_snapshot_id: str | None = None,
    ) -> bool:
        """True only when non-stale, generation succeeded, and static checks did not reject."""

        if self.is_stale(
            current_source=current_source,
            current_cell_seq=current_cell_seq,
            current_snapshot_id=current_snapshot_id,
        ):
            return False

        if self.status != OptimizationLifecycleStatus.READY:
            return False

        if (
            not self.optimization.ok
            or not (self.candidate_code or "").strip()
            or self.validation is None
        ):
            return False

        if not (
            self.validation.syntax_ok
            and self.validation.safety.safe
            and self.validation.input_preservation.ok
        ):
            return False

        return self.validation.status not in _BLOCKING_VALIDATION_STATUSES


@dataclass(frozen=True, kw_only=True)
class AnalysisTarget:
    """The latest analysed cell with at least one known operation: what ``%nexus optimize`` and
    ``%nexus suggestions`` act on. A cell without a known operation (``import os``, a model
    configuration cell) never replaces it, so it can never become the optimization target."""

    source: str
    cell_seq: int
    source_hash: str
    report: CellReport
    risk: RiskReport | None
    coverage: tuple[OpCoverage, ...] = ()
    opportunity: Opportunity | None = None
    # Length of IPython's input history when the cell was analysed (None: history unavailable)
    # and whether it came from a ``%%nexus`` preview; together they locate the cell's own entry.
    history_len: int | None = None
    from_preview: bool = False


def _normalize_cell(source: str) -> str:
    return source.replace("\r\n", "\n").strip()


def _preview_body(entry: str) -> str | None:
    """The body of a ``%%nexus`` history entry, or None when ``entry`` is not a preview cell."""
    first, _, rest = _normalize_cell(entry).partition("\n")
    if first.split()[:1] != ["%%nexus"]:
        return None
    return _normalize_cell(rest)


def locate_downstream(
    hist: list[str], target_source: str, history_len: int | None, *, from_preview: bool
) -> tuple[str, ...] | None:
    """History entries recorded after the analysed cell, or None when its entry is not found.

    The entry is located by POSITION (``history_len`` at analysis time) and confirmed by an exact
    normalized source match, so repeated or overlapping cell sources cannot select the wrong
    entry. IPython triggers ``pre_run_cell`` before storing the input, so an executed cell sits at
    ``history_len``; the slot before it is accepted too, for front ends that store first. A
    ``%%nexus`` preview runs after its magic cell was stored, so it sits at ``history_len - 1``
    and is matched on its body. With nothing recorded since the analysis there is no later cell.
    None means "later cells unknown": callers must then keep every output.
    """
    if history_len is None:
        return None
    if len(hist) <= history_len:
        return ()
    want = _normalize_cell(target_source)

    def matches(i: int) -> bool:
        if not 0 <= i < len(hist) or not want:
            return False
        entry = hist[i] or ""
        if from_preview:
            return _preview_body(entry) == want
        return _normalize_cell(entry) == want

    if from_preview:
        index = history_len - 1 if matches(history_len - 1) else None
    elif matches(history_len):
        index = history_len
    elif matches(history_len - 1):
        index = history_len - 1
    else:
        index = None
    if index is None:
        return None
    return tuple(src for src in hist[index + 1 :] if src and not _is_nexus_command(src))


def _is_nexus_command(source: str) -> bool:
    """``%nexus ...`` lines and ``%%nexus`` preview cells: NEXUS's own commands, never analysed."""
    stripped = source.strip()
    if stripped.startswith("%%nexus"):
        return True
    return stripped.startswith("%nexus") and "\n" not in stripped


def _has_hard_deadline_firing(report: CellReport) -> bool:
    return any(
        (item.features.get("tier1") or {}).get("hard_deadline_fired")
        for item in report.estimates
    )


class NexusSession:
    """State and hook handlers for one IPython shell.

    Every hook body swallows all exceptions (logged at debug level). ``_in_hook`` stops NEXUS
    from analysing anything triggered while it is already analysing; ``_active`` counts cells
    between pre_run_cell and post_run_cell so a cell run from inside a cell
    (``get_ipython().run_cell``) is ignored instead of clobbering the outer one.
    """

    def __init__(
        self,
        shell: Any,
        *,
        pipeline: Pipeline | None = None,
        budget_s: float = DEFAULT_BUDGET_S,
        printer: Callable[[str], None] | None = None,
    ) -> None:
        self._shell = shell
        self.pipeline = pipeline or Pipeline(tier=DEFAULT_TIER)
        self.budget_s = budget_s
        self._printer = printer or print
        self.enabled = True
        self.verbose = False
        self.rich_ui = True

        self.last_report: CellReport | None = None
        self.last_risk: RiskReport | None = None
        self.last_source: str | None = None

        self.last_optimization: OptimizationRecord | None = None
        self.last_snapshot_id: str | None = None

        self.deadline_firings = 0
        self.suggestions: list[Any] = []
        self.history: list[ExecutionHistoryEntry] = []

        self.enabled_rules: set[str] = (
            set()
        )  # suggestion rules that are off by default and opted in

        self.triggers = TriggerConfig()
        self.target: AnalysisTarget | None = None
        self.opportunity: Opportunity | None = None
        self.last_coverage: list[OpCoverage] = []
        self.last_note: str | None = None  # e.g. the Tier 0 retry after a hard deadline

        self._cell_seq = 0
        self._in_hook = False
        self._active = 0
        self._tier0_pipeline: Pipeline | None = None
        self._run_started: float | None = None  # perf_counter when the analysed cell began running

    def pre_run_cell(self, *args: Any) -> None:
        try:
            self._pre(args[0] if args else None)
        except Exception:
            log.debug("nexus: pre_run_cell failed", exc_info=True)

    def post_run_cell(self, *args: Any) -> None:
        try:
            if self._in_hook:
                return
            if self._active > 0:
                self._active -= 1
            if self._active == 0 and self._run_started is not None:
                self._record_actual(time.perf_counter() - self._run_started)
                self._run_started = None
        except Exception:
            log.debug("nexus: post_run_cell failed", exc_info=True)

    def _record_actual(self, wall_s: float) -> None:
        """Attach the measured wall time and post-cell kernel RSS to the latest history entry."""
        if not self.history or self.history[-1].seq != self._cell_seq:
            return
        rss = None
        try:
            import psutil

            rss = int(psutil.Process().memory_info().rss)
        except Exception:
            log.debug("nexus: RSS after cell unavailable", exc_info=True)
        self.history[-1] = replace(self.history[-1], actual_wall_s=wall_s, rss_after=rss)

    def _display_or_print(self, plain_text: str, html_body: str | None) -> None:
        if html_body is not None and self.rich_ui and self._printer is print:
            try:
                from IPython.display import display

                display(NexusView(html_body=html_body, text_body=plain_text))
                return
            except Exception:
                log.debug(
                    "nexus: rich display failed; falling back to plain text",
                    exc_info=True,
                )

        self._printer(plain_text)

    def _extra_notes(self, report: CellReport) -> list[str]:
        """Session-level notes the frozen report does not carry (deadline retry, rejected stats)."""
        notes = [self.last_note] if self.last_note else []
        return notes + ["WARNING: " + w for w in rejected_statistics(report)]

    def _notes(self, report: CellReport) -> list[str]:
        return self._extra_notes(report) + fallback_notes(report)

    def _coverage_lines(self) -> list[str]:
        return [
            "  not estimated: " + c.describe() for c in self.last_coverage if not c.estimated
        ]

    def _emit_report(
        self, report: CellReport, risk: RiskReport | None, *, force: bool = False
    ) -> None:
        """Show the verdict. Non-verbose mode shows alerts, triggered opportunities and (unless
        turned off) UNKNOWN verdicts, so that silence never stands for "unknown"."""
        opp = self.opportunity
        unknown = risk is not None and risk.risk == RiskClass.UNKNOWN
        show = (
            force
            or self.verbose
            or (risk is not None and risk.risk.is_alert)
            or opp is not None
            or (unknown and self.triggers.show_unknown)
        )
        if not show:
            return

        notes = self._notes(report)
        if self.verbose or force:
            plain = format_report(report)
            if risk is not None:
                plain = f"{plain}\n{risk.format()}"
        elif risk is not None:
            plain = risk.format()
        else:
            plain = "[nexus] no estimate"
        plain += "".join("\n  " + n for n in notes)
        plain += "".join("\n" + line for line in self._coverage_lines())
        if opp is not None:
            plain += "\n" + opp.format()

        html_body = (
            render_risk_html(
                risk,
                report,
                history=self.history,
                include_ops=self.verbose or force or unknown,
                coverage=self.last_coverage,
                opportunity=opp,
                extra_notes=self._extra_notes(report),
            )
            if risk is not None
            else None
        )
        self._display_or_print(plain, html_body)

    def _invalidate_last_optimization(self) -> None:
        """Invalidate the retained candidate and clear its current snapshot identity."""
        self.last_snapshot_id = None

        if self.last_optimization is not None:
            self.last_optimization = replace(
                self.last_optimization,
                status=OptimizationLifecycleStatus.STALE,
                invalidated=True,
            )

    def is_last_optimization_eligible_for_approval(self) -> bool:
        """Check the retained candidate against the current session identity.

        This is a state check only. It does not execute the candidate.
        """
        record = self.last_optimization
        target = self.target

        if record is None or self.last_snapshot_id is None or target is None:
            return False

        return record.is_eligible_for_approval(
            current_source=target.source,
            current_cell_seq=target.cell_seq,
            current_snapshot_id=self.last_snapshot_id,
        )

    def optimization_status(self) -> str:
        """Lifecycle state of the retained AI candidate against the current session identity."""
        record = self.last_optimization
        if record is None:
            return "[nexus] no optimization attempt in this session"
        target = self.target
        status = record.lifecycle_status(
            current_source=target.source if target else None,
            current_cell_seq=target.cell_seq if target else None,
            current_snapshot_id=self.last_snapshot_id,
        )
        validation = record.validation.status.value if record.validation else "n/a"
        eligible = self.is_last_optimization_eligible_for_approval()
        why = ""
        if not eligible and record.validation is not None:
            v = record.validation
            reasons = (
                v.input_preservation.reasons
                or v.safety.violations
                or ((v.syntax_error,) if v.syntax_error else ())
                or ((_BLOCK_REASONS[v.status],) if v.status in _BLOCK_REASONS else ())
            )
            why = f" ({reasons[0]})" if reasons else ""
        return (
            f"[nexus] optimization for cell #{record.cell_seq}: {status.value}; "
            f"validation {validation}; "
            + ("eligible for approval (%nexus approve)" if eligible else f"NOT eligible for approval{why}")
        )

    def _history_len(self) -> int | None:
        try:
            return len(self._shell.history_manager.input_hist_raw)
        except Exception:
            return None

    def _downstream_sources(self, target: AnalysisTarget) -> tuple[str, ...] | None:
        """Cells executed after ``target`` (IPython input history), for output classification.

        Only cells that already ran are visible to the kernel; ``%nexus`` command lines are
        dropped. Returns None when history is unavailable or the target's own entry cannot be
        identified with confidence (see :func:`locate_downstream`); outputs are then all kept.
        """
        try:
            hist = list(self._shell.history_manager.input_hist_raw)
        except Exception:
            return None
        return locate_downstream(
            hist, target.source, target.history_len, from_preview=target.from_preview
        )

    def approve(self, *, insert: bool = False) -> str:
        """Release an eligible candidate to the user; never executes it.

        Refuses stale, failed and rejected candidates. By default the code is only printed;
        ``insert=True`` (``%nexus approve insert``) also places it in a NEW cell below. Insertion is
        opt-in because under "Run All" a front end may go on to execute the inserted cell.
        """
        record = self.last_optimization
        if record is None:
            return "[nexus] nothing to approve; run %nexus optimize first"
        if not self.is_last_optimization_eligible_for_approval():
            return self.optimization_status() + "\n[nexus] approval refused"
        code = record.candidate_code or ""
        where = "shown below (NOT executed; copy it into a cell to review and run it yourself)"
        if insert:
            try:
                self._shell.set_next_input(code, replace=False)
                where = "inserted as a new cell below (NOT executed; review and run it yourself)"
            except Exception:
                where = "shown below (could not insert a cell; copy it yourself)"
        return (
            f"[nexus] approved candidate for cell #{record.cell_seq}: {where}\n"
            f"# NEXUS AI candidate (NOT executed)\n{code}"
        )

    def _analyse(
        self, source: str, *, force_display: bool = False, from_preview: bool = False
    ) -> None:
        """Analyse ``source`` against the live namespace and update the session state."""
        self._cell_seq += 1
        history_len = self._history_len()
        self.last_report = None
        self.last_risk = None
        self.last_source = source
        self.last_note = None
        self.last_coverage = []
        self.opportunity = None
        self.suggestions = []

        self._invalidate_last_optimization()

        namespace = self._shell.user_ns
        report = self._run_pipeline(self.pipeline, source, namespace)
        if report is None:
            self.deadline_firings += 1
            log.debug("nexus: hard deadline fired; retrying at Tier 0")
            report = self._run_pipeline(self._tier0(), source, namespace)
            if report is None:
                if self.triggers.show_unknown or force_display:
                    self._printer(
                        f"[nexus] UNKNOWN: analysis exceeded its {self.budget_s * 1000:.0f} ms "
                        "budget twice; no estimate for this cell (it runs normally)"
                    )
                return
            self.last_note = (
                f"analysis exceeded the {self.budget_s * 1000:.0f} ms budget at tier "
                f"{getattr(self.pipeline, '_tier', '?')}; Tier 0 estimate shown instead"
            )

        self.last_report = report
        self.deadline_firings += int(_has_hard_deadline_firing(report))
        self.last_risk = assess(report)

        if not report.ops:
            if force_display:
                self._printer("[nexus] no known operations in this cell; nothing to estimate")
            return

        self.last_coverage = op_coverage(report, self.pipeline.registry)
        source_hash = hash_source(source)
        self.opportunity = evaluate_triggers(
            self.triggers,
            report,
            self.last_risk,
            cell_seq=self._cell_seq,
            source_hash=source_hash,
        )
        self.target = AnalysisTarget(
            source=source,
            cell_seq=self._cell_seq,
            source_hash=source_hash,
            report=report,
            risk=self.last_risk,
            coverage=tuple(self.last_coverage),
            opportunity=self.opportunity,
            history_len=history_len,
            from_preview=from_preview,
        )
        self.history.append(
            history_entry_from_report(
                self._cell_seq,
                source,
                report,
                self.last_risk,
                opportunity=self.opportunity is not None,
            )
        )
        if len(self.history) > MAX_HISTORY:
            self.history = self.history[-MAX_HISTORY:]

        self._emit_report(report, self.last_risk, force=force_display)

    def _tier0(self) -> Pipeline:
        if self._tier0_pipeline is None:
            self._tier0_pipeline = Pipeline(registry=self.pipeline.registry, tier=0)
        return self._tier0_pipeline

    def _run_pipeline(
        self, pipeline: Pipeline, source: str, namespace: Any
    ) -> CellReport | None:
        """One budgeted pipeline run; None when its hard deadline fires."""
        deadline = Deadline(self.budget_s)
        try:
            return run_with_timeout(
                lambda: pipeline.run(source, namespace, deadline),
                self.budget_s + _GRACE_S,
            )
        except TimeoutError:
            return None

    def preview(self, source: str) -> None:
        """``%%nexus``: analyse a cell body WITHOUT running it (the pre-execution check)."""
        if self._in_hook:
            return
        self._in_hook = True
        try:
            self._analyse(source, force_display=True, from_preview=True)
        except Exception:
            log.debug("nexus: preview failed", exc_info=True)
            self._printer("[nexus] could not analyse this cell")
        finally:
            self._in_hook = False

    def warm_up(self) -> None:
        """Import and exercise the analysis path once so the first real cell meets its budget."""
        try:
            import numpy as np
            import pandas as pd

            frame = pd.DataFrame({"k": np.arange(64) % 4, "v": np.arange(64.0)})
            ns = {"pd": pd, "np": np, "_w": frame}
            src = "_a = _w.sort_values('v')\n_b = _w.groupby('k')['v'].sum()\n_c = _w.drop_duplicates()"
            report = self.pipeline.run(src, ns, Deadline(5.0))
            assess(report)
            op_coverage(report, self.pipeline.registry)
        except Exception:
            log.debug("nexus: warm-up failed", exc_info=True)

    def _pre(self, info: Any) -> None:
        if self._in_hook:
            return

        self._active += 1

        try:
            if self._active > 1 or not self.enabled:
                return

            source = getattr(info, "raw_cell", None)

            if not isinstance(source, str) or not source.strip():
                return

            if _is_nexus_command(source):
                return

            self._in_hook = True

            try:
                self._analyse(source)
            finally:
                self._in_hook = False
                self._run_started = time.perf_counter()

        except BaseException as exc:
            if not isinstance(exc, Exception):
                self._active = max(0, self._active - 1)
            raise

    def set_tier(self, tier: int) -> str:
        """Tier 0 (closed form), 1 (statistics, the default) or 2 (the controller may dry-run."""
        self.pipeline = Pipeline(tier=tier)

        extra = (
            " (Tier 2 dry runs enabled: the controller may escalate)"
            if tier == 2
            else ""
        )

        return f"[nexus] tier {tier}{extra}"

    def status(self) -> str:
        parts = [
            f"NEXUS: {'on' if self.enabled else 'off'}",
            f"tier {getattr(self.pipeline, '_tier', '?')}",
            f"verbose {'on' if self.verbose else 'off'}",
            f"models registered: {len(self.pipeline.registry)}",
            f"time budget: {self.budget_s * 1000:.0f} ms",
            f"hard-deadline firings: {self.deadline_firings}",
        ]

        if self.last_report is not None:
            parts.append(
                f"last analysis: {self.last_report.elapsed_s * 1000:.1f} ms"
            )

        return ", ".join(parts)

    def _view_state(
        self,
    ) -> tuple[CellReport | None, RiskReport | None, list[OpCoverage], Opportunity | None]:
        """What explain/dashboard show: the last cell if it had a known operation, else the
        analysis target (a later ``import`` or configuration cell must not blank the view)."""
        report = self.last_report
        if (report is None or not report.ops) and self.target is not None:
            t = self.target
            return t.report, t.risk, list(t.coverage), t.opportunity
        return report, self.last_risk, self.last_coverage, self.opportunity

    def explain(self) -> str:
        """Full report of the last analysed cell with a known operation (estimates, risk)."""
        report, risk, coverage, opp = self._view_state()
        if report is None:
            return "[nexus] no analysed cell yet"

        parts = [format_report(report)]

        if risk is not None:
            parts.append(risk.format())
        parts.extend("  " + n for n in self._notes(report))
        parts.extend("  not estimated: " + c.describe() for c in coverage if not c.estimated)
        if opp is not None:
            parts.append(opp.format())

        return "\n".join(parts)

    def dashboard(self) -> NexusView:
        """Native Jupyter monitoring view for the latest cell and session history."""
        report, risk, coverage, opp = self._view_state()
        html_body = render_dashboard_html(
            report,
            risk,
            history=self.history,
            coverage=coverage,
            opportunity=opp,
        )

        return NexusView(
            html_body=html_body,
            text_body=self.explain(),
        )

    def set_rule(self, name: str, enable: bool) -> str:
        """Opt a suggestion rule that is off by default in or out; unknown names are refused."""
        from nexus.suggestions.rules import RULES

        known = {r.name: r for r in RULES}

        if name not in known:
            return (
                f"[nexus] unknown rule {name!r}; "
                f"known: {', '.join(sorted(known))}"
            )

        (self.enabled_rules.add if enable else self.enabled_rules.discard)(name)

        default = known[name].enabled_by_default

        return (
            f"[nexus] rule {name}: "
            f"{'on' if default or name in self.enabled_rules else 'off'}"
        )

    def show_suggestions(self, namespace: Any) -> str:
        """Compute and list ranked suggestions for the last cell (nothing is executed)."""
        from nexus.suggestions import suggest

        target = self.target
        if target is None:
            return "[nexus] no analysed cell with a known operation"
        report, source = target.report, target.source

        self.suggestions = suggest(
            source,
            namespace,
            report.inspection,
            report.ops,
            enable=self.enabled_rules,
        )

        if not self.suggestions:
            return (
                "[nexus] no suggestion that is provably safe "
                "and saves enough memory"
            )

        lines = describe_all(self.suggestions)
        lines.append(
            "Use %nexus apply <n> to print the modified source (it is not run)."
        )

        return "\n".join(lines)

    def apply(self, n: int) -> str:
        """The modified source of suggestion ``n``; never executed or written anywhere."""
        if not 1 <= n <= len(self.suggestions):
            return "[nexus] no such suggestion; run %nexus suggestions first"

        sg = self.suggestions[n - 1]

        return (
            f"# suggested cell (NOT executed) - {sg.title} "
            f"[{sg.semantics}]\n{sg.modified_source}"
        )

    def optimize_last_cell(
        self,
        *,
        client: Any = None,
        optimizer: Any = None,
    ) -> str:
        """Request an AI whole-cell alternative for the analysis target (never executed).

        The target is the latest analysed cell with a known operation, so a configuration cell
        run afterwards (``os.environ[...] = ...``) is never optimized by mistake. The target is
        re-analysed against the current namespace first, so the prompt and the comparison use
        the live data, not the state at the time the cell was first seen.
        """
        from nexus.ai_context import build_cell_context, classify_outputs
        from nexus.ai_optimize import CellOptimizer
        from nexus.ai_render import format_optimization_report
        from nexus.ai_validate import validate_candidate
        from nexus.ollama_client import (
            OllamaClient,
            OllamaConfig,
            OllamaConfigError,
        )

        target = self.target
        if target is None:
            return (
                "[nexus] no analysed cell yet with a known pandas/NumPy operation; "
                "run (or preview with %%nexus) the cell to optimize first"
            )

        source = target.source
        seq = target.cell_seq
        started_at = (self._cell_seq, self.last_source)
        fresh = self._run_pipeline(self.pipeline, source, self._shell.user_ns)
        if fresh is None or not fresh.ops:
            fresh = target.report
        report, risk = fresh, assess(fresh)

        # Invalidate any previous optimization record before starting a new attempt.
        self._invalidate_last_optimization()

        # Required outputs: names a later cell reads, or whose final value is the cell's result.
        # Intermediates (tmp, work) may be removed; validation blocks a candidate that drops a
        # required output (MISSING_REQUIRED_OUTPUT is never eligible for approval).
        outputs = classify_outputs(source, self._downstream_sources(target))
        if not outputs.complete:
            # Without a classification NEXUS cannot tell a removable intermediate from a result
            # the notebook needs, so no candidate is requested (fail closed, never an empty set).
            return (
                f"[nexus] output classification failed: {outputs.failure}. "
                "Optimization was not attempted (no AI candidate was requested)."
            )
        required = tuple(outputs.required)
        snapshot = build_cell_context(
            report,
            risk,
            source=source,
            cell_seq=seq,
            required_outputs=required,
        )

        # Track the identity of the snapshot currently being optimized.
        self.last_snapshot_id = snapshot.snapshot_id

        if client is None and optimizer is None:
            try:
                cfg = OllamaConfig.from_env()
            except OllamaConfigError as exc:
                return f"[nexus] Ollama configuration error: {exc}"

            client = OllamaClient(cfg)

        opt = optimizer if optimizer is not None else CellOptimizer(client)

        if not opt._client.config.enabled:
            return (
                "[nexus] Ollama is disabled "
                "(set NEXUS_OLLAMA_ENABLED=true to enable %nexus optimize)"
            )

        result = opt.optimize(
            snapshot,
            current_source=source,
            current_cell_seq=seq,
        )

        # Re-check source, sequence, and snapshot identity after generation: a cell analysed in
        # the meantime replaces the target or clears last_snapshot_id.
        current = self.target
        if (
            current is None
            or (self._cell_seq, self.last_source) != started_at
            or snapshot.is_stale(
                current_source=current.source,
                current_cell_seq=current.cell_seq,
                current_snapshot_id=self.last_snapshot_id,
            )
        ):
            self.last_optimization = OptimizationRecord(
                original_source=source,
                candidate_code=(
                    result.suggestion.alternative_code
                    if result.suggestion
                    else None
                ),
                snapshot=snapshot,
                source_hash=snapshot.source_hash,
                cell_seq=snapshot.cell_seq,
                snapshot_id=snapshot.snapshot_id,
                optimization=result,
                validation=None,
                created_at=time.time(),
                status=OptimizationLifecycleStatus.STALE,
                invalidated=True,
            )

            return (
                "[nexus] cell changed while optimization was running; "
                "discarding stale result"
            )

        if not result.ok or result.suggestion is None:
            self.last_optimization = OptimizationRecord(
                original_source=source,
                candidate_code=None,
                snapshot=snapshot,
                source_hash=snapshot.source_hash,
                cell_seq=snapshot.cell_seq,
                snapshot_id=snapshot.snapshot_id,
                optimization=result,
                validation=None,
                created_at=time.time(),
                status=OptimizationLifecycleStatus.FAILED,
                invalidated=False,
            )

            return (
                f"[nexus] optimization failed "
                f"({result.error_kind or 'error'}): {result.error}"
            )

        validation = validate_candidate(
            result.suggestion.alternative_code,
            original_report=report,
            original_risk=risk,
            namespace=self._shell.user_ns,
            pipeline=self.pipeline,
            suggestion=result.suggestion,
            required_outputs=required,
        )

        comp = validation.comparison

        self.last_optimization = OptimizationRecord(
            original_source=source,
            candidate_code=result.suggestion.alternative_code,
            snapshot=snapshot,
            source_hash=snapshot.source_hash,
            cell_seq=snapshot.cell_seq,
            snapshot_id=snapshot.snapshot_id,
            optimization=result,
            validation=validation,
            original_summary=comp.original if comp is not None else None,
            candidate_summary=comp.alternative if comp is not None else None,
            created_at=time.time(),
            status=OptimizationLifecycleStatus.READY,
            invalidated=False,
        )

        return (
            format_optimization_report(
                source,
                validation,
                result.suggestion,
            )
            + "\n\n"
            + self.optimization_status()
        )
