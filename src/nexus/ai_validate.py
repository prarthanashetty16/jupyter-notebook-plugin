"""Static validation and NEXUS resource comparison for AI-generated cell candidates.

Explicit static safety policy:
- Parses the candidate with ``ast.parse()`` and never executes it.
- Rejects disallowed constructs (``exec``, ``eval``, ``compile``, ``__import__``,
  ``open``, ``subprocess``, shell/OS process execution, network modules, dynamic
  import/ctypes/pickle, etc.).
- AST inspection is a best-effort static guard, NOT a complete Python sandbox; static
  checks cannot guarantee arbitrary Python code is safe, semantically equivalent, or
  faster.
- Runs the existing NEXUS analyzer and Tier <= 1 models (never Tier 2 dry-run) to
  re-estimate resources and compare against the original cell without inventing
  estimates for unknown operations.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from nexus.ai_optimize import OptimizationSuggestion
from nexus.models.base import Estimate
from nexus.pipeline import CellReport, Pipeline
from nexus.risk import RiskReport, assess, combine

SAFETY_POLICY_NOTE = (
    "AST safety checks are a best-effort static guard, not a complete Python sandbox; "
    "passing static checks does not prove semantic equivalence or performance improvement."
)

_DISALLOWED_BUILTINS = frozenset(
    {
        "exec",
        "eval",
        "compile",
        "__import__",
        "open",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
    }
)

_DISALLOWED_MODULES = frozenset(
    {
        "subprocess",
        "os",
        "sys",
        "shutil",
        "socket",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "http",
        "ftplib",
        "smtplib",
        "telnetlib",
        "paramiko",
        "websocket",
        "importlib",
        "ctypes",
        "cffi",
        "pickle",
        "marshal",
        "pty",
        "commands",
        "builtins",
    }
)

_DISALLOWED_ATTR_CALLS = frozenset(
    {
        "system",
        "popen",
        "spawn",
        "spawnl",
        "spawnv",
        "execl",
        "execv",
        "execve",
        "fork",
        "rmtree",
        "unlink",
        "remove",
        "rmdir",
        "write_text",
        "write_bytes",
        "urlopen",
    }
)


class ValidationStatus(str, Enum):
    """Outcome of static validation and NEXUS resource comparison."""

    STATIC_CHECKS_PASSED = "STATIC_CHECKS_PASSED"
    NO_ESTIMATED_IMPROVEMENT = "NO_ESTIMATED_IMPROVEMENT"
    UNKNOWN_COVERAGE = "UNKNOWN_COVERAGE"
    REJECTED = "REJECTED"


STATUS_DESCRIPTIONS: dict[ValidationStatus, str] = {
    ValidationStatus.STATIC_CHECKS_PASSED: (
        "Syntax and static safety checks passed, both cells have full NEXUS coverage, "
        "and NEXUS estimates lower peak RAM or execution time (not benchmarked or proven equivalent)."
    ),
    ValidationStatus.NO_ESTIMATED_IMPROVEMENT: (
        "Syntax and static safety checks passed with full NEXUS coverage, "
        "but NEXUS estimates no RAM or time improvement over the original cell."
    ),
    ValidationStatus.UNKNOWN_COVERAGE: (
        "Syntax and static safety checks passed, but NEXUS lacks complete coverage "
        "for either the original or alternative cell; resource comparison is incomplete."
    ),
    ValidationStatus.REJECTED: (
        "Candidate failed Python syntax validation or static safety checks."
    ),
}


@dataclass(frozen=True, kw_only=True)
class SafetyCheckResult:
    """Result of AST-based static safety inspection."""

    safe: bool
    violations: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class CellEstimateSummary:
    """Summary of NEXUS cell-level estimates for comparison."""

    ram_low: int | None = None
    ram_expected: int | None = None
    ram_high: int | None = None
    time_low: float | None = None
    time_expected: float | None = None
    time_high: float | None = None
    confidence: float | None = None
    risk_class: str | None = None
    covered_operations: int = 0
    total_operations: int = 0
    partial: bool = False
    supported_ops: tuple[str, ...] = ()
    unsupported_ops: tuple[str, ...] = ()
    drivers: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class ResourceComparison:
    """Side-by-side comparison of NEXUS estimates for original vs. candidate."""

    original: CellEstimateSummary
    alternative: CellEstimateSummary
    comparison_complete: bool
    ram_savings_bytes: int | None = None
    ram_savings_pct: float | None = None
    time_savings_s: float | None = None
    time_savings_pct: float | None = None
    note: str = ""


@dataclass(frozen=True, kw_only=True)
class CandidateValidationResult:
    """Full static validation, NEXUS analysis, and comparison result."""

    status: ValidationStatus
    status_description: str
    syntax_ok: bool
    syntax_error: str | None = None
    safety: SafetyCheckResult = SafetyCheckResult(safe=False)
    candidate_code: str = ""
    suggestion: OptimizationSuggestion | None = None
    candidate_report: CellReport | None = None
    candidate_risk: RiskReport | None = None
    comparison: ResourceComparison | None = None


class _SafetyVisitor(ast.NodeVisitor):
    """Collect disallowed AST constructs without executing any code."""

    def __init__(self) -> None:
        self.violations: list[str] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            root = alias.name.split(".", 1)[0]
            if root in _DISALLOWED_MODULES:
                self.violations.append(
                    f"line {node.lineno}: disallowed import {alias.name!r}"
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module:
            root = node.module.split(".", 1)[0]
            if root in _DISALLOWED_MODULES:
                self.violations.append(
                    f"line {node.lineno}: disallowed import from {node.module!r}"
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name) and func.id in _DISALLOWED_BUILTINS:
            self.violations.append(
                f"line {node.lineno}: disallowed call {func.id}()"
            )
        elif isinstance(func, ast.Attribute):
            if func.attr in _DISALLOWED_ATTR_CALLS:
                self.violations.append(
                    f"line {node.lineno}: disallowed attribute call .{func.attr}()"
                )
            if isinstance(func.value, ast.Name) and func.value.id in _DISALLOWED_MODULES:
                self.violations.append(
                    f"line {node.lineno}: disallowed module call {func.value.id}.{func.attr}()"
                )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr.startswith("__") and node.attr.endswith("__"):
            if node.attr in {"__import__", "__builtins__", "__subclasses__", "__globals__"}:
                self.violations.append(
                    f"line {node.lineno}: disallowed dunder attribute {node.attr!r}"
                )
        self.generic_visit(node)


def check_ast_safety(tree: ast.AST) -> SafetyCheckResult:
    """Inspect a parsed AST for disallowed constructs."""
    visitor = _SafetyVisitor()
    visitor.visit(tree)
    return SafetyCheckResult(safe=not visitor.violations, violations=tuple(visitor.violations))


def _summarize_report(
    report: CellReport,
    risk: RiskReport | None,
) -> CellEstimateSummary:
    covered_ids = {id(item.op) for item in report.estimates}
    supported = tuple(op.name for op in report.ops if id(op) in covered_ids)
    unsupported = tuple(op.name for op in report.ops if id(op) not in covered_ids)

    combined: Estimate | None = (
        combine([item.estimate for item in report.estimates]) if report.estimates else None
    )
    time_low = combined.time_low if combined is not None else None
    time_expected = combined.time_expected if combined is not None else None
    time_high = combined.time_high if combined is not None else None

    if risk is not None:
        ram_low = risk.ram_low
        ram_expected = risk.ram_expected
        ram_high = risk.ram_high
        confidence = risk.confidence
        risk_class = risk.risk.value
        partial = risk.partial
        covered_ops = (
            risk.covered_operations if risk.covered_operations is not None else len(supported)
        )
        total_ops = risk.total_operations if risk.total_operations is not None else len(report.ops)
        drivers = risk.drivers
    else:
        ram_low = combined.ram_low if combined is not None else None
        ram_expected = combined.ram_expected if combined is not None else None
        ram_high = combined.ram_high if combined is not None else None
        confidence = combined.confidence if combined is not None else None
        risk_class = None
        partial = len(unsupported) > 0
        covered_ops = len(supported)
        total_ops = len(report.ops)
        drivers = tuple(combined.drivers) if combined is not None else ()

    return CellEstimateSummary(
        ram_low=ram_low,
        ram_expected=ram_expected,
        ram_high=ram_high,
        time_low=time_low,
        time_expected=time_expected,
        time_high=time_high,
        confidence=confidence,
        risk_class=risk_class,
        covered_operations=covered_ops,
        total_operations=total_ops,
        partial=partial,
        supported_ops=supported,
        unsupported_ops=unsupported,
        drivers=drivers,
    )


def _compare_summaries(
    original: CellEstimateSummary,
    alternative: CellEstimateSummary,
) -> tuple[ResourceComparison, ValidationStatus]:
    orig_complete = (
        original.total_operations > 0
        and not original.partial
        and original.ram_expected is not None
    )
    alt_complete = (
        alternative.total_operations > 0
        and not alternative.partial
        and alternative.ram_expected is not None
    )

    if not orig_complete or not alt_complete:
        reasons: list[str] = []
        if not orig_complete:
            reasons.append("original cell lacks complete NEXUS coverage")
        if not alt_complete:
            reasons.append("alternative cell lacks complete NEXUS coverage")
        comp = ResourceComparison(
            original=original,
            alternative=alternative,
            comparison_complete=False,
            note="; ".join(reasons),
        )
        return comp, ValidationStatus.UNKNOWN_COVERAGE

    assert original.ram_expected is not None and alternative.ram_expected is not None
    ram_savings = original.ram_expected - alternative.ram_expected
    ram_pct = (ram_savings / original.ram_expected * 100.0) if original.ram_expected > 0 else 0.0

    time_savings: float | None = None
    time_pct: float | None = None
    if original.time_expected is not None and alternative.time_expected is not None:
        time_savings = original.time_expected - alternative.time_expected
        time_pct = (
            (time_savings / original.time_expected * 100.0)
            if original.time_expected > 0
            else 0.0
        )

    improved = ram_savings > 0 or (
        ram_savings == 0 and time_savings is not None and time_savings > 0
    )
    status = (
        ValidationStatus.STATIC_CHECKS_PASSED
        if improved
        else ValidationStatus.NO_ESTIMATED_IMPROVEMENT
    )
    comp = ResourceComparison(
        original=original,
        alternative=alternative,
        comparison_complete=True,
        ram_savings_bytes=ram_savings,
        ram_savings_pct=ram_pct,
        time_savings_s=time_savings,
        time_savings_pct=time_pct,
    )
    return comp, status


def validate_candidate(
    candidate_code: str,
    *,
    original_report: CellReport,
    original_risk: RiskReport | None,
    namespace: Mapping[str, Any],
    pipeline: Pipeline | None = None,
    suggestion: OptimizationSuggestion | None = None,
) -> CandidateValidationResult:
    """Statically validate ``candidate_code`` and compare NEXUS estimates (never executes code)."""
    if not isinstance(candidate_code, str) or not candidate_code.strip():
        return CandidateValidationResult(
            status=ValidationStatus.REJECTED,
            status_description=STATUS_DESCRIPTIONS[ValidationStatus.REJECTED],
            syntax_ok=False,
            syntax_error="Candidate code is empty",
            candidate_code=candidate_code or "",
            suggestion=suggestion,
        )

    try:
        tree = ast.parse(candidate_code)
    except SyntaxError as exc:
        loc = f"line {exc.lineno}, col {exc.offset}" if exc.lineno else "unknown location"
        return CandidateValidationResult(
            status=ValidationStatus.REJECTED,
            status_description=STATUS_DESCRIPTIONS[ValidationStatus.REJECTED],
            syntax_ok=False,
            syntax_error=f"SyntaxError at {loc}: {exc.msg}",
            candidate_code=candidate_code,
            suggestion=suggestion,
        )
    except (ValueError, RecursionError, MemoryError, OverflowError) as exc:
        return CandidateValidationResult(
            status=ValidationStatus.REJECTED,
            status_description=STATUS_DESCRIPTIONS[ValidationStatus.REJECTED],
            syntax_ok=False,
            syntax_error=f"Could not parse candidate ({type(exc).__name__}): {exc}",
            candidate_code=candidate_code,
            suggestion=suggestion,
        )

    safety = check_ast_safety(tree)
    if not safety.safe:
        return CandidateValidationResult(
            status=ValidationStatus.REJECTED,
            status_description=STATUS_DESCRIPTIONS[ValidationStatus.REJECTED],
            syntax_ok=True,
            safety=safety,
            candidate_code=candidate_code,
            suggestion=suggestion,
        )

    # Cap at Tier 1 so Tier 2 dry-run never executes AI-generated code.
    base_pipe = pipeline if pipeline is not None else Pipeline(tier=1)
    static_tier = min(getattr(base_pipe, "_tier", 1), 1)
    static_pipe = Pipeline(
        registry=base_pipe.registry,
        inspector=base_pipe._inspector,
        probe=base_pipe._probe,
        tier=static_tier,
    )
    candidate_report = static_pipe.run(candidate_code, namespace)
    candidate_risk = assess(candidate_report)

    orig_summary = _summarize_report(original_report, original_risk)
    alt_summary = _summarize_report(candidate_report, candidate_risk)
    comparison, status = _compare_summaries(orig_summary, alt_summary)

    return CandidateValidationResult(
        status=status,
        status_description=STATUS_DESCRIPTIONS[status],
        syntax_ok=True,
        safety=safety,
        candidate_code=candidate_code,
        suggestion=suggestion,
        candidate_report=candidate_report,
        candidate_risk=candidate_risk,
        comparison=comparison,
    )
