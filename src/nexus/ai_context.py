"""Immutable cell context snapshot builder for AI optimization.

Captures only safe, read-only NEXUS analysis metadata (cell source, detected ops,
estimates, confidence/coverage, cost drivers, object shapes/dtypes/sizes, and
available memory). Never reads or serializes DataFrame contents, notebook outputs,
arbitrary variable values, or credentials/secrets.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from typing import Any

from nexus.pipeline import CellReport
from nexus.risk import RiskReport
from nexus.state import (
    ArrayDescriptor,
    Descriptor,
    FileDescriptor,
    FrameDescriptor,
    SeriesDescriptor,
)

MAX_DTYPES_PER_OBJECT = 50


def hash_source(source: str) -> str:
    """Return a stable SHA-256 hex digest for cell source text."""
    return hashlib.sha256(source.encode("utf-8", errors="replace")).hexdigest()


@dataclass(frozen=True, kw_only=True)
class OperationSummary:
    """Immutable summary of one detected operation and its NEXUS estimate."""

    name: str
    lineno: int
    variables: tuple[str, ...] = ()
    model: str | None = None
    ram_low: int | None = None
    ram_expected: int | None = None
    ram_high: int | None = None
    time_low: float | None = None
    time_expected: float | None = None
    time_high: float | None = None
    confidence: float | None = None
    tier: int | None = None
    drivers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "lineno": self.lineno,
            "variables": list(self.variables),
            "model": self.model,
            "ram_low": self.ram_low,
            "ram_expected": self.ram_expected,
            "ram_high": self.ram_high,
            "time_low": self.time_low,
            "time_expected": self.time_expected,
            "time_high": self.time_high,
            "confidence": self.confidence,
            "tier": self.tier,
            "drivers": list(self.drivers),
        }


@dataclass(frozen=True, kw_only=True)
class ObjectMetadata:
    """Immutable structural metadata for a variable or file (never its values)."""

    name: str
    kind: str
    nbytes: int = 0
    sampled: bool = False
    shape: tuple[int, ...] | None = None
    dtype: str | None = None
    dtypes: tuple[tuple[str, str], ...] = ()
    dtype_counts: tuple[tuple[str, int], ...] = ()
    text_columns: int | None = None
    index_kind: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "nbytes": self.nbytes,
            "sampled": self.sampled,
        }
        if self.shape is not None:
            out["shape"] = list(self.shape)
        if self.dtype is not None:
            out["dtype"] = self.dtype
        if self.dtypes:
            out["dtypes"] = dict(self.dtypes)
        if self.dtype_counts:
            out["dtype_counts"] = dict(self.dtype_counts)
        if self.text_columns is not None:
            out["text_columns"] = self.text_columns
        if self.index_kind is not None:
            out["index_kind"] = self.index_kind
        return out


@dataclass(frozen=True, kw_only=True)
class MemoryContext:
    """Available-memory snapshot at cell analysis time."""

    available_bytes: int | None = None
    total_bytes: int | None = None
    cgroup_limit_bytes: int | None = None
    swap_free_bytes: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "available_bytes": self.available_bytes,
            "total_bytes": self.total_bytes,
            "cgroup_limit_bytes": self.cgroup_limit_bytes,
            "swap_free_bytes": self.swap_free_bytes,
        }


@dataclass(frozen=True, kw_only=True)
class CellContextSnapshot:
    """Immutable snapshot of the latest analyzed cell for AI optimization."""

    snapshot_id: str
    cell_seq: int
    source_hash: str
    created_at: float
    source: str
    operations: tuple[OperationSummary, ...] = ()
    objects: tuple[ObjectMetadata, ...] = ()
    memory: MemoryContext | None = None
    risk_class: str | None = None
    risk_reason: str | None = None
    ram_low: int | None = None
    ram_expected: int | None = None
    ram_high: int | None = None
    time_bucket: str | None = None
    confidence: float | None = None
    tier: int | None = None
    partial: bool = False
    covered_operations: int = 0
    total_operations: int = 0
    cost_drivers: tuple[str, ...] = ()
    required_outputs: tuple[str, ...] = ()

    def is_stale(
        self,
        *,
        current_source: str | None = None,
        current_snapshot_id: str | None = None,
        current_cell_seq: int | None = None,
    ) -> bool:
        """True when the notebook has moved on from this snapshot."""
        if current_snapshot_id is not None and current_snapshot_id != self.snapshot_id:
            return True
        if current_cell_seq is not None and current_cell_seq != self.cell_seq:
            return True
        if current_source is not None and hash_source(current_source) != self.source_hash:
            return True
        return False

    def to_prompt_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable metadata view without sensitive values."""
        return {
            "snapshot_id": self.snapshot_id,
            "cell_seq": self.cell_seq,
            "risk_class": self.risk_class,
            "risk_reason": self.risk_reason,
            "ram_low_bytes": self.ram_low,
            "ram_expected_bytes": self.ram_expected,
            "ram_high_bytes": self.ram_high,
            "time_bucket": self.time_bucket,
            "confidence": self.confidence,
            "tier": self.tier,
            "coverage": {
                "partial": self.partial,
                "covered_operations": self.covered_operations,
                "total_operations": self.total_operations,
            },
            "cost_drivers": list(self.cost_drivers),
            "required_outputs": list(self.required_outputs),
            "operations": [op.to_dict() for op in self.operations],
            "objects": [obj.to_dict() for obj in self.objects],
            "memory": self.memory.to_dict() if self.memory is not None else None,
        }


def _descriptor_to_metadata(desc: Descriptor) -> ObjectMetadata:
    if isinstance(desc, FrameDescriptor):
        dtypes_items = tuple(list(desc.dtypes.items())[:MAX_DTYPES_PER_OBJECT])
        counts_items = tuple(desc.dtype_counts.items())
        return ObjectMetadata(
            name=desc.name,
            kind=desc.kind,
            nbytes=desc.nbytes,
            sampled=desc.sampled,
            shape=desc.shape,
            dtypes=dtypes_items,
            dtype_counts=counts_items,
            text_columns=desc.text_columns,
            index_kind=desc.index_kind,
        )
    if isinstance(desc, SeriesDescriptor):
        return ObjectMetadata(
            name=desc.name,
            kind=desc.kind,
            nbytes=desc.nbytes,
            sampled=desc.sampled,
            shape=desc.shape,
            dtype=desc.dtype,
            index_kind=desc.index_kind,
        )
    if isinstance(desc, ArrayDescriptor):
        return ObjectMetadata(
            name=desc.name,
            kind=desc.kind,
            nbytes=desc.nbytes,
            sampled=desc.sampled,
            shape=desc.shape,
            dtype=desc.dtype,
        )
    if isinstance(desc, FileDescriptor):
        return ObjectMetadata(
            name=desc.name,
            kind=desc.kind,
            nbytes=desc.nbytes,
            sampled=desc.sampled,
        )
    return ObjectMetadata(
        name=desc.name,
        kind=desc.kind,
        nbytes=desc.nbytes,
        sampled=desc.sampled,
    )


def _add_target_names(target: Any, names: list[str]) -> None:
    import ast

    if isinstance(target, ast.Name):
        if not target.id.startswith("_") and target.id not in names:
            names.append(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            _add_target_names(elt, names)
    elif isinstance(target, ast.Starred):
        _add_target_names(target.value, names)


def assigned_outputs(source: str) -> tuple[str, ...]:
    """Names the cell binds at top level, in order (``_``-prefixed names excluded).

    A later cell may read any of them and NEXUS cannot see later cells, so the optimization
    prompt names them and the report warns when an alternative drops one. IPython magics are
    stripped first so a ``%%time`` cell still parses. Unparseable source yields ().
    """
    import ast

    from nexus.analyzer import strip_magics

    try:
        tree = ast.parse(strip_magics(source))
    except (SyntaxError, ValueError, RecursionError):
        return ()
    names: list[str] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                _add_target_names(tgt, names)
        elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)) and stmt.value is not None:
            _add_target_names(stmt.target, names)
    return tuple(names)


def build_cell_context(
    report: CellReport,
    risk: RiskReport | None = None,
    *,
    source: str | None = None,
    cell_seq: int = 0,
    snapshot_id: str | None = None,
    required_outputs: tuple[str, ...] = (),
) -> CellContextSnapshot:
    """Construct an immutable :class:`CellContextSnapshot` from a NEXUS ``CellReport``."""
    cell_source = report.source if source is None else source
    src_hash = hash_source(cell_source)
    sid = snapshot_id or f"{cell_seq}:{src_hash[:12]}:{uuid.uuid4().hex[:8]}"

    est_by_op = {id(item.op): item for item in report.estimates}
    operations: list[OperationSummary] = []
    for op in report.ops:
        item = est_by_op.get(id(op))
        if item is not None:
            est = item.estimate
            operations.append(
                OperationSummary(
                    name=op.name,
                    lineno=op.lineno,
                    variables=tuple(op.variables),
                    model=item.model,
                    ram_low=est.ram_low,
                    ram_expected=est.ram_expected,
                    ram_high=est.ram_high,
                    time_low=est.time_low,
                    time_expected=est.time_expected,
                    time_high=est.time_high,
                    confidence=est.confidence,
                    tier=est.tier,
                    drivers=tuple(est.drivers),
                )
            )
        else:
            operations.append(
                OperationSummary(
                    name=op.name,
                    lineno=op.lineno,
                    variables=tuple(op.variables),
                )
            )

    objects = tuple(
        [_descriptor_to_metadata(d) for d in report.inspection.variables.values()]
        + [_descriptor_to_metadata(f) for f in report.inspection.files.values()]
    )

    memory: MemoryContext | None = None
    if report.resources is not None:
        r = report.resources
        memory = MemoryContext(
            available_bytes=r.effective_available,
            total_bytes=r.effective_total,
            cgroup_limit_bytes=r.cgroup.limit if r.cgroup else None,
            swap_free_bytes=r.swap_free,
        )

    covered = len(est_by_op)
    total_ops = len(report.ops)

    # Aggregate drivers: prefer RiskReport drivers, else union of operation drivers.
    if risk is not None and risk.drivers:
        drivers = tuple(risk.drivers)
    else:
        seen_drivers: list[str] = []
        for item in report.estimates:
            for d in item.estimate.drivers:
                if d not in seen_drivers:
                    seen_drivers.append(d)
        drivers = tuple(seen_drivers)

    ram_low = risk.ram_low if risk is not None else None
    ram_expected = risk.ram_expected if risk is not None else None
    ram_high = risk.ram_high if risk is not None else None
    confidence = risk.confidence if risk is not None else None
    tier = risk.tier if risk is not None else None
    if risk is None and report.estimates:
        ram_low = max(e.estimate.ram_low for e in report.estimates)
        ram_expected = max(e.estimate.ram_expected for e in report.estimates)
        ram_high = sum(e.estimate.ram_high for e in report.estimates)
        confidence = min(e.estimate.confidence for e in report.estimates)
        tier = max(e.estimate.tier for e in report.estimates)

    return CellContextSnapshot(
        snapshot_id=sid,
        cell_seq=cell_seq,
        source_hash=src_hash,
        created_at=time.monotonic(),
        source=cell_source,
        operations=tuple(operations),
        objects=objects,
        memory=memory,
        risk_class=risk.risk.value if risk is not None else None,
        risk_reason=risk.reason if risk is not None else None,
        ram_low=ram_low,
        ram_expected=ram_expected,
        ram_high=ram_high,
        time_bucket=risk.time_bucket if risk is not None else None,
        confidence=confidence,
        tier=tier,
        partial=risk.partial if risk is not None else (covered < total_ops),
        covered_operations=(
            risk.covered_operations
            if risk is not None and risk.covered_operations is not None
            else covered
        ),
        total_operations=(
            risk.total_operations
            if risk is not None and risk.total_operations is not None
            else total_ops
        ),
        cost_drivers=drivers,
        required_outputs=tuple(required_outputs),
    )


class ContextBuilder:
    """Tracks the latest analyzed cell snapshot and detects stale snapshots."""

    def __init__(self) -> None:
        self._seq = 0
        self._latest: CellContextSnapshot | None = None

    @property
    def latest(self) -> CellContextSnapshot | None:
        return self._latest

    def capture(
        self,
        report: CellReport,
        risk: RiskReport | None = None,
        *,
        source: str | None = None,
        required_outputs: tuple[str, ...] = (),
    ) -> CellContextSnapshot:
        """Capture a new immutable snapshot and advance the cell sequence counter."""
        self._seq += 1
        snap = build_cell_context(
            report, risk, source=source, cell_seq=self._seq, required_outputs=required_outputs
        )
        self._latest = snap
        return snap

    def is_stale(
        self,
        snapshot: CellContextSnapshot,
        *,
        current_source: str | None = None,
    ) -> bool:
        """Return True if ``snapshot`` no longer matches the latest captured cell."""
        if self._latest is None:
            return True
        return snapshot.is_stale(
            current_source=current_source,
            current_snapshot_id=self._latest.snapshot_id,
            current_cell_seq=self._latest.cell_seq,
        )
