"""Live Ollama integration test (skipped honestly when Ollama is disabled or unreachable)."""

from __future__ import annotations

import os

import pytest

from nexus.ai_diagnostics import run_ollama_diagnostics
from nexus.ollama_client import OllamaConfig


def test_live_ollama_connectivity_and_probe() -> None:
    """Exercise a real running Ollama instance when configured; skip otherwise."""
    if os.environ.get("NEXUS_OLLAMA_ENABLED", "").strip().lower() not in (
        "1",
        "true",
        "yes",
        "on",
    ):
        pytest.skip("NEXUS_OLLAMA_ENABLED is not enabled for live Ollama test")

    cfg = OllamaConfig.from_env()
    report = run_ollama_diagnostics(cfg)
    conn = next((c for c in report.checks if c.name == "service_connectivity"), None)
    if conn is not None and not conn.ok:
        pytest.skip(f"Live Ollama service unavailable: {conn.detail}")
    assert report.ready, report.format()
