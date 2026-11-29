"""Synthetic fixtures used by the headless notebook demo."""

from __future__ import annotations

import numpy as np
import pandas as pd


def make_measure_frame(rows: int = 1_000_000) -> pd.DataFrame:
    """Create a deterministic frame for the drop_duplicates measurement."""
    values = np.arange(rows, dtype=np.int64)
    return pd.DataFrame({"key": values, "value": values % 10})


def drop_duplicates(frame: pd.DataFrame) -> pd.DataFrame:
    """Run the measured operation in a fresh child process."""
    return frame.drop_duplicates()


def make_retail_data(rows: int = 1_000_000, seed: int = 42) -> dict[str, pd.DataFrame]:
    """Deterministic retail tables for the end-to-end demo notebook.

    ``orders`` has one row per order line; ``stores`` is a small dimension table. ``region`` is
    text so string-hashing cost drivers appear; everything else is numeric.
    """
    rng = np.random.default_rng(seed)
    orders = pd.DataFrame(
        {
            "order_id": np.arange(rows, dtype=np.int64),
            "customer_id": rng.integers(0, max(rows // 20, 1), rows),
            "store_id": rng.integers(0, 200, rows),
            "quantity": rng.integers(1, 10, rows),
            "amount": rng.gamma(2.0, 30.0, rows).round(2),
        }
    )
    stores = pd.DataFrame(
        {
            "store_id": np.arange(200, dtype=np.int64),
            "region": rng.choice(["north", "south", "east", "west"], 200),
            "size_m2": rng.integers(200, 5000, 200),
        }
    )
    return {"orders": orders, "stores": stores}


def save_numeric_frames(frames: dict[str, pd.DataFrame], directory: str) -> None:
    """Write numeric frames as one ``.npy`` per column (the benchmark's on-disk input)."""
    import json
    from pathlib import Path

    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for name, frame in frames.items():
        cols = []
        for i, col in enumerate(frame.columns):
            np.save(root / f"{name}_{i}.npy", frame[col].to_numpy())
            cols.append(col)
        manifest[name] = cols
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def load_numeric_frames(directory: str) -> dict[str, pd.DataFrame]:
    """Load frames written by ``save_numeric_frames`` without a consolidating copy.

    ``copy=False`` keeps the loaded arrays as the frame's columns, so the setup's own peak stays
    near one copy of the data and the operation's peak is measurable on platforms without a
    peak-counter reset (Windows, macOS).
    """
    import json
    from pathlib import Path

    root = Path(directory)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    return {
        name: pd.DataFrame(
            {col: np.load(root / f"{name}_{i}.npy") for i, col in enumerate(cols)}, copy=False
        )
        for name, cols in manifest.items()
    }


# Benchmark operations: module-level so ``nexus.measure.measure_call`` can run them in a fresh
# spawned process. Each is exactly the expression the notebook predicts.
BENCH_SOURCES: dict[str, str] = {
    "sort_values": "result = orders.sort_values('amount')",
    "groupby_sum": "result = orders.groupby('store_id')['amount'].sum()",
    "drop_duplicates": "result = orders.drop_duplicates(['customer_id'])",
    "merge_left": "result = orders.merge(store_sizes, on='store_id', how='left')",
}


def bench_sort_values(ns: dict[str, pd.DataFrame]) -> pd.DataFrame:
    return ns["orders"].sort_values("amount")


def bench_groupby_sum(ns: dict[str, pd.DataFrame]) -> pd.Series:
    return ns["orders"].groupby("store_id")["amount"].sum()


def bench_drop_duplicates(ns: dict[str, pd.DataFrame]) -> pd.DataFrame:
    return ns["orders"].drop_duplicates(["customer_id"])


def bench_merge_left(ns: dict[str, pd.DataFrame]) -> pd.DataFrame:
    return ns["orders"].merge(ns["store_sizes"], on="store_id", how="left")


BENCH_FUNCS = {
    "sort_values": bench_sort_values,
    "groupby_sum": bench_groupby_sum,
    "drop_duplicates": bench_drop_duplicates,
    "merge_left": bench_merge_left,
}


def make_merge_frames(rows: int = 1_000_000) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build wide one-to-one join inputs that make column pruning visible."""
    keys = np.arange(rows, dtype=np.int64)
    left = pd.DataFrame({"key": keys, "left_value": keys % 100})
    right = pd.DataFrame({"key": keys.copy(), "right_value": keys % 200})
    for i in range(8):
        left[f"left_extra{i}"] = keys + i
        right[f"right_extra{i}"] = keys + i
    return left, right
