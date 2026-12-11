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
    INPUT_REASSIGNMENT = "INPUT_REASSIGNMENT"
    INPUT_DATA_REPLACEMENT = "INPUT_DATA_REPLACEMENT"
    MISSING_REQUIRED_OUTPUT = "MISSING_REQUIRED_OUTPUT"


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
    ValidationStatus.INPUT_REASSIGNMENT: (
        "Candidate unexpectedly reassigns or deletes an existing kernel input variable."
    ),
    ValidationStatus.INPUT_DATA_REPLACEMENT: (
        "Candidate replaces an existing kernel input variable with newly constructed or toy data."
    ),
    ValidationStatus.MISSING_REQUIRED_OUTPUT: (
        "Candidate does not assign all required output variables."
    ),
}


@dataclass(frozen=True, kw_only=True)
class SafetyCheckResult:
    """Result of AST-based static safety inspection."""

    safe: bool
    violations: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class InputPreservationResult:
    """Result of static input-variable and output-binding preservation checks."""

    ok: bool
    status: ValidationStatus | None = None
    reasons: tuple[str, ...] = ()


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
    input_preservation: InputPreservationResult = InputPreservationResult(ok=True)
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
                self.violations.append(f"line {node.lineno}: disallowed import {alias.name!r}")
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
            self.violations.append(f"line {node.lineno}: disallowed call {func.id}()")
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


_DATA_CONSTRUCTOR_CALLS = frozenset(
    {
        "DataFrame",
        "Series",
        "array",
        "asarray",
        "zeros",
        "ones",
        "empty",
        "full",
        "arange",
        "linspace",
        "rand",
        "randn",
        "randint",
        "random",
        "standard_normal",
    }
)


def _is_data_constructor_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.List | ast.Dict | ast.Tuple | ast.Set):
        return True
    if isinstance(node, ast.Call):
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id in _DATA_CONSTRUCTOR_CALLS:
            return True
        if isinstance(fn, ast.Attribute) and fn.attr in _DATA_CONSTRUCTOR_CALLS:
            return True
    return False


def _names_loaded(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def _external_inputs_from_source(
    original_source: str,
    original_report: CellReport,
    namespace: Mapping[str, Any],
) -> set[str]:
    inspected = set(original_report.inspection.variables.keys())
    if not original_source.strip():
        return inspected
    from nexus.analyzer import strip_magics

    try:
        # A %%time / %time cell is not plain Python; strip magics as the analyzer does.
        orig_tree = ast.parse(strip_magics(original_source))
    except (SyntaxError, ValueError):
        return inspected
    loaded = _names_loaded(orig_tree)
    assigned_first: set[str] = set()
    for stmt in orig_tree.body:
        if isinstance(stmt, ast.Assign):
            rhs_loaded = _names_loaded(stmt.value)
            for tgt in stmt.targets:
                if (
                    isinstance(tgt, ast.Name)
                    and tgt.id not in rhs_loaded
                    and tgt.id not in inspected
                ):
                    assigned_first.add(tgt.id)
    known = inspected | {
        k for k, v in namespace.items() if not k.startswith("_") and type(v).__name__ != "module"
    }
    return (loaded & known) - assigned_first


def _check_assign_target(
    tgt: ast.Name,
    lineno: int,
    rhs_loaded: set[str],
    rhs: ast.AST,
    external_inputs: set[str],
) -> tuple[ValidationStatus | None, str | None]:
    if tgt.id not in external_inputs:
        return None, None
    if _is_data_constructor_expr(rhs):
        return (
            ValidationStatus.INPUT_DATA_REPLACEMENT,
            f"line {lineno}: input variable {tgt.id!r} replaced with newly constructed data",
        )
    if tgt.id not in rhs_loaded:
        return (
            ValidationStatus.INPUT_REASSIGNMENT,
            f"line {lineno}: input variable {tgt.id!r} reassigned without reading original value",
        )
    return None, None


def _iter_assignments(node: ast.AST) -> list[tuple[ast.Name, ast.AST]]:
    if isinstance(node, ast.Assign):
        return [(t, node.value) for t in node.targets if isinstance(t, ast.Name)]
    if (
        isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.value is not None
    ):
        return [(node.target, node.value)]
    return []


def _collect_preservation_issues(
    tree: ast.AST,
    external_inputs: set[str],
) -> tuple[ValidationStatus | None, list[str], set[str]]:
    reasons: list[str] = []
    status: ValidationStatus | None = None
    assigned: set[str] = set()
    for node in ast.walk(tree):
        for tgt, rhs in _iter_assignments(node):
            assigned.add(tgt.id)
            st, msg = _check_assign_target(
                tgt, node.lineno, _names_loaded(rhs), rhs, external_inputs
            )
            if msg:
                status = st if st == ValidationStatus.INPUT_DATA_REPLACEMENT else (status or st)
                reasons.append(msg)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            assigned.add(node.target.id)
        elif isinstance(node, ast.Delete):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and (
                    tgt.id in external_inputs or tgt.id not in assigned
                ):
                    status = status or ValidationStatus.INPUT_REASSIGNMENT
                    reasons.append(f"line {node.lineno}: unexpected deletion of {tgt.id!r}")
    return status, reasons, assigned


def check_input_preservation(
    tree: ast.AST,
    *,
    original_source: str,
    original_report: CellReport,
    namespace: Mapping[str, Any],
    required_outputs: tuple[str, ...] = (),
) -> InputPreservationResult:
    """Check that candidate preserves external inputs and assigns required outputs."""
    external_inputs = _external_inputs_from_source(original_source, original_report, namespace)
    status, reasons, _ = _collect_preservation_issues(tree, external_inputs)
    if reasons:
        return InputPreservationResult(
            ok=False,
            status=status or ValidationStatus.INPUT_REASSIGNMENT,
            reasons=tuple(reasons),
        )
    from nexus.ai_context import surviving_names

    # Only bindings in the notebook namespace count, with the same rules as classify_outputs:
    # loops, branches, with/try/match and tuple or chained targets do; function, class, lambda
    # and comprehension bodies do not. A ``global`` assignment inside a function is not counted
    # either, since nothing proves the function is ever called. A name that a ``del`` may remove
    # and that is not certainly rebound afterwards is not produced either.
    assigned_in_cand = set(surviving_names(tree))
    missing = [name for name in required_outputs if name not in assigned_in_cand]
    if missing:
        return InputPreservationResult(
            ok=False,
            status=ValidationStatus.MISSING_REQUIRED_OUTPUT,
            reasons=(f"missing required output assignment(s): {', '.join(missing)}",),
        )
    return InputPreservationResult(ok=True)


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
        original.total_operations > 0 and not original.partial and original.ram_expected is not None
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
            (time_savings / original.time_expected * 100.0) if original.time_expected > 0 else 0.0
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
    required_outputs: tuple[str, ...] = (),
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

    preservation = check_input_preservation(
        tree,
        original_source=original_report.source,
        original_report=original_report,
        namespace=namespace,
        required_outputs=required_outputs,
    )
    if not preservation.ok:
        rej_status = preservation.status or ValidationStatus.INPUT_REASSIGNMENT
        return CandidateValidationResult(
            status=rej_status,
            status_description=STATUS_DESCRIPTIONS[rej_status],
            syntax_ok=True,
            safety=safety,
            input_preservation=preservation,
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
        input_preservation=preservation,
        candidate_code=candidate_code,
        suggestion=suggestion,
        candidate_report=candidate_report,
        candidate_risk=candidate_risk,
        comparison=comparison,
    )
