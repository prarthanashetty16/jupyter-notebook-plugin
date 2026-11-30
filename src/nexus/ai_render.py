"""Plain-text Jupyter rendering for ``%nexus optimize`` results."""

from __future__ import annotations

from nexus.ai_optimize import OptimizationSuggestion
from nexus.ai_validate import CandidateValidationResult, CellEstimateSummary
from nexus.render import human_bytes
from nexus.timebuckets import describe as describe_time


def _fmt_ram_range(summary: CellEstimateSummary) -> str:
    if summary.ram_expected is None:
        return "unavailable"
    low = human_bytes(summary.ram_low or 0)
    high = human_bytes(summary.ram_high or 0)
    exp = human_bytes(summary.ram_expected)
    return f"{low}-{high} (expected {exp})"


def _fmt_time_range(summary: CellEstimateSummary) -> str:
    if (
        summary.time_low is None
        or summary.time_expected is None
        or summary.time_high is None
    ):
        return "unavailable"
    return describe_time(summary.time_low, summary.time_expected, summary.time_high)


def _fmt_coverage(summary: CellEstimateSummary) -> str:
    if summary.total_operations == 0:
        return "0 supported operations detected"
    status = "partial" if summary.partial else "complete"
    return f"{summary.covered_operations}/{summary.total_operations} operations ({status})"


def _indented_code(code: str) -> list[str]:
    return [f"    {line}" for line in code.rstrip("\n").splitlines()] or ["    <empty>"]


def _dropped_names(original_source: str, candidate: str) -> list[str]:
    """Top-level names the original assigns that the candidate never assigns (advisory)."""
    import ast

    from nexus.ai_context import assigned_outputs

    try:
        cand = {
            n.id for n in ast.walk(ast.parse(candidate)) if isinstance(n, ast.Name)
            and isinstance(n.ctx, ast.Store)
        }
    except (SyntaxError, ValueError):
        return []
    return [n for n in assigned_outputs(original_source) if n not in cand]


def _dropped_lines(
    original_source: str, candidate: str, validation: CandidateValidationResult | None = None
) -> list[str]:
    """Advisory line for removed intermediates; required outputs are reported (and blocked) by
    the input/output preservation check instead, so they are not repeated here."""
    import re

    reasons = " ".join(validation.input_preservation.reasons) if validation is not None else ""
    dropped = [
        n for n in _dropped_names(original_source, candidate) if not re.search(rf"\b{n}\b", reasons)
    ]
    if not dropped:
        return []
    return [
        f"  WARNING: the alternative no longer assigns {', '.join(dropped)} (treated as "
        "intermediate); a later cell that reads them would fail."
    ]


def format_optimization_report(
    original_source: str,
    validation: CandidateValidationResult,
    suggestion: OptimizationSuggestion,
) -> str:
    """Format the side-by-side original, AI alternative, static validation, and comparison."""
    lines: list[str] = [
        f"[nexus] AI optimization: {suggestion.title} (model: {suggestion.model})",
        "  NOTE: AI-generated and statically checked only — correctness is UNVERIFIED",
        "        until independently tested, and savings below are PREDICTED (not measured).",
        "        Original cell is unchanged and generated code was NOT executed.",
        "",
        "Original cell:",
        *_indented_code(original_source),
    ]

    comp = validation.comparison
    if comp is not None:
        orig = comp.original
        lines.extend(
            [
                f"  RAM: {_fmt_ram_range(orig)}",
                f"  Time: {_fmt_time_range(orig)}",
                f"  Risk: {orig.risk_class or 'UNKNOWN'}",
            ]
        )

    lines.extend(
        [
            "",
            "AI-generated alternative (review and copy manually; not executed):",
            *_indented_code(suggestion.alternative_code),
        ]
    )
    if suggestion.rationale:
        lines.append("  Explanation:")
        lines.extend(f"    - {item}" for item in suggestion.rationale)
    if suggestion.assumptions:
        lines.append("  Assumptions:")
        lines.extend(f"    - {item}" for item in suggestion.assumptions)
    if suggestion.tradeoffs:
        lines.append("  Trade-offs:")
        lines.extend(f"    - {item}" for item in suggestion.tradeoffs)

    lines.extend(
        [
            "",
            f"Static validation: {validation.status.value}",
            f"  {validation.status_description}",
            f"  Syntax: {'OK' if validation.syntax_ok else f'FAILED ({validation.syntax_error})'}",
            f"  Safety checks: {'OK' if validation.safety.safe else 'FAILED'}",
        ]
    )
    if not validation.safety.safe and validation.safety.violations:
        lines.extend(f"    - {v}" for v in validation.safety.violations)
    if not validation.input_preservation.ok and validation.input_preservation.reasons:
        lines.append("  Input/output preservation: FAILED")
        lines.extend(f"    - {r}" for r in validation.input_preservation.reasons)
    lines.extend(_dropped_lines(original_source, suggestion.alternative_code, validation))

    if comp is not None:
        alt = comp.alternative
        lines.extend(
            [
                f"  Supported operations: {', '.join(alt.supported_ops) or 'none'}",
                f"  Unsupported operations: {', '.join(alt.unsupported_ops) or 'none'}",
                f"  Coverage: {_fmt_coverage(alt)}",
                "",
                "Resource comparison (NEXUS estimates):",
                f"  Original    | RAM: {_fmt_ram_range(comp.original)} | Time: {_fmt_time_range(comp.original)} | Coverage: {_fmt_coverage(comp.original)}",
                f"  Alternative | RAM: {_fmt_ram_range(alt)} | Time: {_fmt_time_range(alt)} | Coverage: {_fmt_coverage(alt)}",
            ]
        )
        if comp.comparison_complete and comp.ram_savings_bytes is not None:
            ram_dir = "savings" if comp.ram_savings_bytes >= 0 else "increase"
            lines.append(
                f"  Predicted RAM {ram_dir} (NEXUS estimate, not measured): "
                f"{human_bytes(abs(comp.ram_savings_bytes))} "
                f"({abs(comp.ram_savings_pct or 0.0):.1f}%)"
            )
            if comp.time_savings_s is not None:
                time_dir = "savings" if comp.time_savings_s >= 0 else "increase"
                lines.append(
                    f"  Predicted time {time_dir} (NEXUS estimate, not measured): "
                    f"{abs(comp.time_savings_s):.3f} s "
                    f"({abs(comp.time_savings_pct or 0.0):.1f}%)"
                )
        else:
            lines.append(
                f"  Comparison incomplete: {comp.note or 'insufficient NEXUS operation coverage'}"
            )

    return "\n".join(lines)
