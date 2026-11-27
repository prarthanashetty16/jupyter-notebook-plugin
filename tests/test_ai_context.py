"""Tests for nexus.ai_context: immutable snapshots, secret exclusion, and staleness."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError

import numpy as np
import pandas as pd
import pytest

from nexus.ai_context import CellContextSnapshot, ContextBuilder, build_cell_context
from nexus.pipeline import Pipeline
from nexus.risk import assess


def test_context_builder_captures_required_metadata() -> None:
    df = pd.DataFrame(
        {
            "user_id": np.arange(100, dtype=np.int64),
            "secret_token": ["SUPER_SECRET_VALUE_DO_NOT_LEAK"] * 100,
        }
    )
    namespace = {
        "pd": pd,
        "df": df,
        "API_KEY": "sk-live-9876543210",
        "DB_PASSWORD": "my-secret-password",
        "arbitrary_dict": {"private_key": "-----BEGIN PRIVATE KEY-----"},
    }
    source = "out = df.sort_values('user_id')\n"
    report = Pipeline(tier=1).run(source, namespace)
    risk = assess(report)

    builder = ContextBuilder()
    snap = builder.capture(report, risk)

    assert isinstance(snap, CellContextSnapshot)
    assert snap.source == source
    assert snap.cell_seq == 1
    assert len(snap.operations) == 1
    assert snap.operations[0].name == "sort_values"
    assert snap.operations[0].lineno == 1
    assert snap.ram_expected is not None and snap.ram_expected > 0
    assert snap.ram_low is not None and snap.ram_high is not None
    assert snap.time_bucket is not None
    assert snap.confidence is not None
    assert snap.covered_operations == 1
    assert snap.total_operations == 1
    assert snap.cost_drivers
    assert snap.memory is not None and (snap.memory.available_bytes or 0) > 0

    df_meta = next(obj for obj in snap.objects if obj.name == "df")
    assert df_meta.kind == "DataFrame"
    assert df_meta.shape == (100, 2)
    assert df_meta.nbytes > 0
    assert dict(df_meta.dtypes)["user_id"] == "int64"

    # Snapshot must be immutable
    with pytest.raises(FrozenInstanceError):
        snap.source = "mutated"  # type: ignore[misc]


def test_context_excludes_values_outputs_and_secrets() -> None:
    df = pd.DataFrame(
        {
            "a": [1, 2, 3],
            "payload": ["SENSITIVE_ROW_CELL_1", "SENSITIVE_ROW_CELL_2", "SENSITIVE_ROW_CELL_3"],
        }
    )
    namespace = {
        "df": df,
        "OPENAI_API_KEY": "sk-secret-12345",
        "AWS_SECRET_ACCESS_KEY": "aws-secret-xyz",
        "Out": {1: "Notebook output cell text"},
        "_": "Last output text",
        "extra_note": "ARBITRARY_VARIABLE_VALUE",
    }
    source = "res = df.copy()"
    report = Pipeline(tier=1).run(source, namespace)
    risk = assess(report)
    snap = build_cell_context(report, risk)

    serialized = json.dumps(snap.to_prompt_dict())
    for forbidden in (
        "SENSITIVE_ROW_CELL_1",
        "sk-secret-12345",
        "aws-secret-xyz",
        "Notebook output cell text",
        "Last output text",
        "ARBITRARY_VARIABLE_VALUE",
        "OPENAI_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
    ):
        assert forbidden not in serialized


def test_stale_snapshot_detection() -> None:
    df = pd.DataFrame({"x": [1, 2, 3]})
    ns = {"df": df}
    pipe = Pipeline(tier=1)
    builder = ContextBuilder()

    src1 = "y = df.copy()"
    snap1 = builder.capture(pipe.run(src1, ns))
    assert not builder.is_stale(snap1, current_source=src1)
    assert builder.is_stale(snap1, current_source="y = df.sort_values('x')")

    src2 = "z = df.sort_values('x')"
    snap2 = builder.capture(pipe.run(src2, ns))
    assert builder.is_stale(snap1)
    assert not builder.is_stale(snap2, current_source=src2)
    assert snap1.is_stale(current_snapshot_id=snap2.snapshot_id)
    assert snap1.is_stale(current_cell_seq=snap2.cell_seq)
    assert snap1.is_stale(current_source=src2)
