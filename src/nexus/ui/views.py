"""Native Jupyter HTML/text views for NEXUS risk, headroom, and execution history."""

from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from nexus.coverage import time_unavailable_reason
from nexus.pipeline import CellReport
from nexus.render import fallback_notes, human_bytes, human_seconds
from nexus.risk import RiskClass, RiskReport
from nexus.ui.theme import NEXUS_CSS

RISK_LABELS: dict[RiskClass, str] = {
    RiskClass.OK: "LOW RISK",
    RiskClass.WARN: "REVIEW RECOMMENDED",
    RiskClass.HIGH_RISK: "HIGH RISK — EXECUTION NOT RECOMMENDED",
    RiskClass.UNKNOWN: "UNKNOWN — INSUFFICIENT INFORMATION",
}


def risk_label(risk: RiskClass) -> str:
    """Plain-language execution verdict for ``risk`` (UNKNOWN is never labelled LOW RISK)."""
    return RISK_LABELS.get(risk, RISK_LABELS[RiskClass.UNKNOWN])


@dataclass(frozen=True, kw_only=True)
class ExecutionHistoryEntry:
    """Immutable record of one analyzed cell in the current notebook session."""

    seq: int
    source_preview: str
    risk_class: str
    risk_label: str
    ram_expected: int | None
    ram_high: int | None
    headroom: int | None
    time_bucket: str | None
    confidence: float | None
    covered_ops: int
    total_ops: int
    analysis_ms: float
    opportunity: bool = False  # an optimization opportunity was surfaced before execution
    actual_wall_s: float | None = None  # MEASURED: wall time from end of analysis to cell end
    rss_after: int | None = None  # MEASURED: kernel RSS after the cell (not a peak)


def history_entry_from_report(
    seq: int,
    source: str,
    report: CellReport,
    risk: RiskReport | None,
    *,
    opportunity: bool = False,
) -> ExecutionHistoryEntry:
    """Create a compact history entry from one NEXUS analysis pass."""
    first_line = next((ln.strip() for ln in source.splitlines() if ln.strip()), "")
    preview = first_line if len(first_line) <= 64 else first_line[:61] + "..."
    covered = len(report.estimates)
    total = len(report.ops)
    if risk is not None:
        return ExecutionHistoryEntry(
            seq=seq,
            source_preview=preview,
            risk_class=risk.risk.value,
            risk_label=risk_label(risk.risk),
            ram_expected=risk.ram_expected,
            ram_high=risk.ram_high,
            headroom=risk.headroom,
            time_bucket=risk.time_bucket,
            confidence=risk.confidence,
            covered_ops=(
                risk.covered_operations if risk.covered_operations is not None else covered
            ),
            total_ops=risk.total_operations if risk.total_operations is not None else total,
            analysis_ms=report.elapsed_s * 1000.0,
            opportunity=opportunity,
        )
    return ExecutionHistoryEntry(
        seq=seq,
        source_preview=preview,
        risk_class=RiskClass.UNKNOWN.value,
        risk_label=risk_label(RiskClass.UNKNOWN),
        ram_expected=None,
        ram_high=None,
        headroom=report.resources.effective_available if report.resources else None,
        time_bucket=None,
        confidence=None,
        covered_ops=covered,
        total_ops=total,
        analysis_ms=report.elapsed_s * 1000.0,
    )


class NexusView:
    """Dual-representation IPython display object (native Jupyter HTML + plain-text fallback)."""

    def __init__(self, *, html_body: str, text_body: str) -> None:
        self._html = html_body
        self._text = text_body

    def _repr_html_(self) -> str:
        return self._html

    def __repr__(self) -> str:
        return self._text

    def __str__(self) -> str:
        return self._text


def _esc(val: object) -> str:
    return html.escape(str(val), quote=True)


def _fmt_coverage(risk: RiskReport, report: CellReport | None) -> str:
    if risk.partial and risk.covered_operations is not None and risk.total_operations is not None:
        return f"{risk.covered_operations}/{risk.total_operations} ops (partial)"
    if report is not None:
        total = len(report.ops)
        covered = len(report.estimates)
        return f"{covered}/{total} ops" if total else "0 ops"
    return "complete"


def _headroom_bar_html(risk: RiskReport) -> str:
    if risk.ram_expected is None or not risk.headroom or risk.headroom <= 0:
        return ""
    pct_exp = min(100.0, max(0.0, (risk.ram_expected / risk.headroom) * 100.0))
    pct_high = (
        min(100.0, max(pct_exp, (risk.ram_high / risk.headroom) * 100.0))
        if risk.ram_high is not None
        else pct_exp
    )
    return (
        '<div class="nexus-bar-wrap">'
        f'<div class="nexus-label">Predicted Peak vs. Live Available RAM '
        f"({pct_exp:.1f}% expected / {pct_high:.1f}% upper bound)</div>"
        '<div class="nexus-bar-track">'
        f'<div class="nexus-bar-fill" style="width:{pct_exp:.1f}%"></div>'
        "</div>"
        "</div>"
    )


def _ops_table_html(report: CellReport, coverage: Sequence[Any] = ()) -> str:
    if not report.ops:
        return ""
    est_by_op = {id(item.op): item for item in report.estimates}
    cov_by_op = {id(c.op): c for c in coverage}
    rows: list[str] = []
    for op in report.ops:
        item = est_by_op.get(id(op))
        if item is not None:
            e = item.estimate
            ram = f"{human_bytes(e.ram_low)}–{human_bytes(e.ram_high)} (exp {human_bytes(e.ram_expected)})"
            model_tier = f"{item.model} (T{e.tier})"
        else:
            cov = cov_by_op.get(id(op))
            model_tier = cov.status.value.replace("_", " ") if cov is not None else "uncovered"
            ram = f"no estimate: {cov.reason}" if cov is not None and cov.reason else "no estimate"
        rows.append(
            "<tr>"
            f'<td class="nexus-mono">L{op.lineno}: {_esc(op.name)}</td>'
            f"<td>{_esc(model_tier)}</td>"
            f'<td class="nexus-mono">{_esc(ram)}</td>'
            "</tr>"
        )
    return (
        '<details class="nexus-details">'
        f"<summary>Detected operations ({len(report.ops)})</summary>"
        '<table class="nexus-table">'
        "<thead><tr><th>Operation</th><th>Model</th><th>Predicted Peak RAM</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></details>"
    )


def render_history_html(history: Sequence[ExecutionHistoryEntry]) -> str:
    """Render collapsible session execution history as native Jupyter HTML."""
    if not history:
        return ""
    rows: list[str] = []
    for entry in reversed(history[-10:]):
        pred_ram = human_bytes(entry.ram_expected) if entry.ram_expected is not None else "n/a"
        headroom = human_bytes(entry.headroom) if entry.headroom is not None else "n/a"
        measured = human_seconds(entry.actual_wall_s) if entry.actual_wall_s is not None else "n/a"
        rss = human_bytes(entry.rss_after) if entry.rss_after is not None else "n/a"
        rows.append(
            "<tr>"
            f'<td class="nexus-mono">#{entry.seq}</td>'
            f'<td class="nexus-mono">{_esc(entry.source_preview)}</td>'
            f"<td>{_esc(entry.risk_label)}</td>"
            f'<td class="nexus-mono">{_esc(pred_ram)}</td>'
            f'<td class="nexus-mono">{_esc(headroom)}</td>'
            f'<td class="nexus-mono">{_esc(entry.time_bucket or "n/a")}</td>'
            f'<td class="nexus-mono">{entry.covered_ops}/{entry.total_ops}</td>'
            f'<td class="nexus-mono">{_esc(measured)}</td>'
            f'<td class="nexus-mono">{_esc(rss)}</td>'
            "</tr>"
        )
    return (
        '<details class="nexus-details">'
        f"<summary>Session execution history ({len(history)} cell(s))</summary>"
        '<table class="nexus-table">'
        "<thead><tr><th>Cell</th><th>Source</th><th>Verdict</th>"
        "<th>Predicted RAM</th><th>Live Headroom</th><th>Predicted Time</th><th>Coverage</th>"
        "<th>Measured Time</th><th>RSS After</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></details>"
    )


def _live_kernel_rss(report: CellReport | None) -> int | None:
    if report is not None and report.resources is not None and report.resources.rss is not None:
        return report.resources.rss
    try:
        import psutil

        return int(psutil.Process().memory_info().rss)
    except Exception:
        return None


def _uncertainty_pills_html(risk: RiskReport, notes: list[str]) -> str:
    pills: list[str] = []
    if risk.partial:
        pills.append('<span class="nexus-pill nexus-pill-warn">PARTIAL COVERAGE</span>')
    if notes:
        pills.append('<span class="nexus-pill nexus-pill-warn">REDUCED ACCURACY</span>')
    if risk.confidence is not None and risk.confidence < 0.70:
        pills.append(
            f'<span class="nexus-pill">LOW CONFIDENCE ({risk.confidence:.2f})</span>'
        )
    return "".join(pills)


def render_risk_html(
    risk: RiskReport,
    report: CellReport | None = None,
    *,
    history: Sequence[ExecutionHistoryEntry] = (),
    include_ops: bool = False,
    coverage: Sequence[Any] = (),
    opportunity: Any = None,
    extra_notes: Sequence[str] = (),
) -> str:
    """Render a compact, theme-aware Jupyter card for a ``RiskReport``.

    ``coverage`` (``nexus.coverage.OpCoverage``) names why each uncovered operation has no
    estimate; ``opportunity`` (``nexus.triggers.Opportunity``) adds the pre-execution
    optimization banner. Every figure on the card is a prediction except the analysis overhead
    and the live RAM / RSS readings, which are labelled as such.
    """
    label = risk_label(risk.risk)
    if risk.ram_expected is not None:
        if risk.partial:
            pred_ram = f">= {human_bytes(risk.ram_low or 0)} (partial)"
        else:
            pred_ram = (
                f"{human_bytes(risk.ram_low or 0)}–{human_bytes(risk.ram_high or 0)} "
                f"(exp {human_bytes(risk.ram_expected)})"
            )
    else:
        pred_ram = "unavailable"

    live_ram = human_bytes(risk.headroom) if risk.headroom is not None else "unavailable"
    if risk.cgroup_limit:
        live_ram += f" (limit {human_bytes(risk.cgroup_limit)})"
    rss_bytes = _live_kernel_rss(report)
    kernel_rss = human_bytes(rss_bytes) if rss_bytes is not None else "n/a"
    no_time = time_unavailable_reason(report, risk) if report is not None else None
    pred_time = (
        f"~{risk.time_bucket}" + (" (long run)" if risk.long_run else "")
        if risk.time_bucket and not risk.partial
        else f"unavailable ({no_time})" if no_time else "unavailable"
    )
    conf = f"{risk.confidence:.2f}" if risk.confidence is not None else "n/a"
    coverage_text = _fmt_coverage(risk, report)
    analysis = human_seconds(report.elapsed_s) if report is not None else "n/a"

    notes = list(extra_notes) + (fallback_notes(report) if report is not None else [])
    notes_html = "".join(f'<div class="nexus-note">{_esc(n)}</div>' for n in notes)
    pills_html = _uncertainty_pills_html(risk, notes)
    est_disclaimer = (
        '<div class="nexus-meta">Note: predictions are pre-execution estimates, '
        "not a guarantee of successful execution.</div>"
        if risk.risk == RiskClass.OK
        else ""
    )

    drivers_html = (
        f'<div class="nexus-meta">Cost drivers: {_esc("; ".join(risk.drivers))}</div>'
        if risk.drivers
        else ""
    )
    if opportunity is not None:
        hint_html = (
            '<div class="nexus-note"><b>Optimization opportunity (before execution):</b> '
            f"{_esc('; '.join(opportunity.reasons))}. Next: "
            '<span class="nexus-mono">%nexus suggestions</span> (rule-based, re-estimated) or '
            '<span class="nexus-mono">%nexus optimize</span> (AI via Ollama; validated, never '
            "executed).</div>"
        )
    elif risk.risk.is_alert:
        hint_html = (
            '<div class="nexus-meta">Tip: run <span class="nexus-mono">%nexus suggestions</span> '
            'or <span class="nexus-mono">%nexus optimize</span> to review alternatives.</div>'
        )
    else:
        hint_html = ""

    ops_html = _ops_table_html(report, coverage) if (include_ops and report is not None) else ""
    hist_html = render_history_html(history)

    return (
        f"{NEXUS_CSS}"
        f'<div class="nexus-card" data-risk="{_esc(risk.risk.value)}">'
        '<div class="nexus-head">'
        f'<span class="nexus-badge">{_esc(label)}</span>'
        f"{pills_html}"
        f'<span class="nexus-reason">{_esc(risk.reason)}</span>'
        "</div>"
        '<div class="nexus-grid">'
        '<div class="nexus-metric">'
        '<div class="nexus-label">Predicted Peak RAM</div>'
        f'<div class="nexus-value">{_esc(pred_ram)}</div>'
        "</div>"
        '<div class="nexus-metric">'
        '<div class="nexus-label">Live Available RAM</div>'
        f'<div class="nexus-value">{_esc(live_ram)}</div>'
        "</div>"
        '<div class="nexus-metric">'
        '<div class="nexus-label">Live Kernel RSS</div>'
        f'<div class="nexus-value">{_esc(kernel_rss)}</div>'
        "</div>"
        '<div class="nexus-metric">'
        '<div class="nexus-label">Predicted Time</div>'
        f'<div class="nexus-value">{_esc(pred_time)}</div>'
        "</div>"
        '<div class="nexus-metric">'
        '<div class="nexus-label">Confidence / Coverage</div>'
        f'<div class="nexus-value">{_esc(conf)} · {_esc(coverage_text)}</div>'
        "</div>"
        '<div class="nexus-metric">'
        '<div class="nexus-label">Analysis Overhead (Actual)</div>'
        f'<div class="nexus-value">{_esc(analysis)}</div>'
        "</div>"
        "</div>"
        f"{_headroom_bar_html(risk)}"
        f"{drivers_html}"
        f"{notes_html}"
        f"{est_disclaimer}"
        f"{hint_html}"
        f"{ops_html}"
        f"{hist_html}"
        "</div>"
    )


def render_dashboard_html(
    report: CellReport | None,
    risk: RiskReport | None,
    *,
    history: Sequence[ExecutionHistoryEntry] = (),
    coverage: Sequence[Any] = (),
    opportunity: Any = None,
) -> str:
    """Render the full NEXUS dashboard HTML (latest cell, its operations, session history)."""
    if risk is not None:
        return render_risk_html(
            risk,
            report,
            history=history,
            include_ops=True,
            coverage=coverage,
            opportunity=opportunity,
        )
    hist_html = render_history_html(history)
    return (
        f"{NEXUS_CSS}"
        '<div class="nexus-card" data-risk="UNKNOWN">'
        '<div class="nexus-head">'
        '<span class="nexus-badge">UNKNOWN — INSUFFICIENT INFORMATION</span>'
        '<span class="nexus-reason">No analysed cell with a known operation yet.</span>'
        "</div>"
        f"{hist_html}"
        "</div>"
    )
