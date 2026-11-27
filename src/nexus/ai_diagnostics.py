"""Phase 6A: Live Ollama connectivity, model verification, and generation diagnostics.

Provides a standalone diagnostic workflow outside Jupyter's pre/post cell hooks so
operators and evaluation harnesses can verify Ollama reachability, installed models,
and structured JSON generation before running Phase 6 benchmarks.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from typing import Any

from nexus.ollama_client import (
    ENV_ENABLED,
    ENV_HOST,
    ENV_MODEL,
    ENV_TIMEOUT,
    OllamaClient,
    OllamaConfig,
    OllamaConfigError,
    OllamaError,
)

_PROBE_MESSAGES: list[dict[str, str]] = [
    {
        "role": "system",
        "content": (
            "Return ONLY a JSON object with a single key 'status' set to 'ok'. "
            "Do not include any other text."
        ),
    },
    {"role": "user", "content": "Respond with {\"status\": \"ok\"}."},
]

_PROBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"status": {"type": "string"}},
    "required": ["status"],
    "additionalProperties": False,
}


@dataclass(frozen=True, kw_only=True)
class DiagnosticCheck:
    """Outcome of one diagnostic step."""

    name: str
    ok: bool
    detail: str
    hint: str | None = None
    elapsed_s: float = 0.0


@dataclass(frozen=True, kw_only=True)
class OllamaDiagnosticsReport:
    """Structured diagnostic summary for live Ollama readiness."""

    ready: bool
    host: str
    model: str
    enabled: bool
    installed_models: tuple[str, ...] = ()
    checks: tuple[DiagnosticCheck, ...] = ()
    total_elapsed_s: float = 0.0

    def format(self) -> str:
        """Render a human-readable diagnostic report."""
        lines = [
            f"[nexus-ollama] ready={self.ready} enabled={self.enabled} "
            f"host={self.host} model={self.model or '<unset>'} "
            f"({self.total_elapsed_s * 1000:.0f} ms)"
        ]
        for chk in self.checks:
            tag = "PASS" if chk.ok else "FAIL"
            lines.append(f"  [{tag}] {chk.name}: {chk.detail}")
            if not chk.ok and chk.hint:
                lines.append(f"         hint: {chk.hint}")
        if self.installed_models:
            lines.append(f"  installed models: {', '.join(self.installed_models)}")
        return "\n".join(lines)


def _probe_generation(client: OllamaClient) -> DiagnosticCheck:
    t0 = time.perf_counter()
    try:
        resp = client.chat(_PROBE_MESSAGES, format_schema=_PROBE_SCHEMA)
    except OllamaError as exc:
        return DiagnosticCheck(
            name="generation_probe",
            ok=False,
            detail=f"Generation probe failed: {exc}",
            hint="Verify the Ollama model is loaded and responsive within NEXUS_OLLAMA_TIMEOUT.",
            elapsed_s=time.perf_counter() - t0,
        )

    if isinstance(resp.get("error"), str) and resp["error"].strip():
        return DiagnosticCheck(
            name="generation_probe",
            ok=False,
            detail=f"Ollama returned model error: {resp['error'].strip()}",
            hint="Check Ollama server logs and model status.",
            elapsed_s=time.perf_counter() - t0,
        )

    msg = resp.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, str) or not content.strip():
        return DiagnosticCheck(
            name="generation_probe",
            ok=False,
            detail="Ollama returned an empty generation response",
            hint="Try a coding-capable model or check Ollama memory limits.",
            elapsed_s=time.perf_counter() - t0,
        )

    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        return DiagnosticCheck(
            name="generation_probe",
            ok=False,
            detail=f"Ollama returned malformed JSON: {exc}",
            hint="Ensure the selected model supports structured JSON output.",
            elapsed_s=time.perf_counter() - t0,
        )

    if not isinstance(parsed, dict) or "status" not in parsed:
        return DiagnosticCheck(
            name="generation_probe",
            ok=False,
            detail=f"Unexpected JSON payload from probe: {parsed!r}",
            hint="Ensure the selected model follows the JSON schema.",
            elapsed_s=time.perf_counter() - t0,
        )

    return DiagnosticCheck(
        name="generation_probe",
        ok=True,
        detail="Structured JSON generation succeeded",
        elapsed_s=time.perf_counter() - t0,
    )


def run_ollama_diagnostics(
    config: OllamaConfig | None = None,
    *,
    client: OllamaClient | None = None,
    probe_generation: bool = True,
) -> OllamaDiagnosticsReport:
    """Run live connectivity, model-availability, and optional generation checks."""
    t_start = time.perf_counter()
    checks: list[DiagnosticCheck] = []

    if client is not None:
        cfg = client.config
    elif config is not None:
        cfg = config
        client = OllamaClient(cfg)
    else:
        try:
            cfg = OllamaConfig.from_env()
        except OllamaConfigError as exc:
            checks.append(
                DiagnosticCheck(
                    name="configuration",
                    ok=False,
                    detail=f"Invalid Ollama configuration: {exc}",
                    hint=(
                        f"Check {ENV_ENABLED}, {ENV_HOST}, {ENV_MODEL}, and {ENV_TIMEOUT}."
                    ),
                )
            )
            return OllamaDiagnosticsReport(
                ready=False,
                host="<invalid>",
                model="",
                enabled=False,
                checks=tuple(checks),
                total_elapsed_s=time.perf_counter() - t_start,
            )
        client = OllamaClient(cfg)

    if not cfg.enabled:
        checks.append(
            DiagnosticCheck(
                name="configuration",
                ok=False,
                detail=f"Ollama is disabled ({ENV_ENABLED}=false)",
                hint=f"Set {ENV_ENABLED}=true to enable live Ollama evaluation.",
            )
        )
        return OllamaDiagnosticsReport(
            ready=False,
            host=cfg.host,
            model=cfg.model,
            enabled=False,
            checks=tuple(checks),
            total_elapsed_s=time.perf_counter() - t_start,
        )

    checks.append(
        DiagnosticCheck(
            name="configuration",
            ok=True,
            detail=f"Enabled (host={cfg.host}, timeout={cfg.timeout:.1f}s)",
        )
    )

    t_conn = time.perf_counter()
    health = client.health_check()
    if not health.ok:
        checks.append(
            DiagnosticCheck(
                name="service_connectivity",
                ok=False,
                detail=health.error or f"Could not reach Ollama at {cfg.host}",
                hint="Start the local Ollama daemon (e.g., `ollama serve`) and verify NEXUS_OLLAMA_HOST.",
                elapsed_s=time.perf_counter() - t_conn,
            )
        )
        return OllamaDiagnosticsReport(
            ready=False,
            host=cfg.host,
            model=cfg.model,
            enabled=True,
            checks=tuple(checks),
            total_elapsed_s=time.perf_counter() - t_start,
        )

    checks.append(
        DiagnosticCheck(
            name="service_connectivity",
            ok=True,
            detail=f"Connected to {cfg.host} ({len(health.models)} model(s) installed)",
            elapsed_s=time.perf_counter() - t_conn,
        )
    )

    t_mod = time.perf_counter()
    avail = client.check_model()
    if not avail.available:
        checks.append(
            DiagnosticCheck(
                name="model_availability",
                ok=False,
                detail=avail.reason or f"Model {cfg.model!r} is unavailable",
                hint=(
                    f"Set {ENV_MODEL} to an installed model or run `ollama pull {cfg.model}`."
                    if cfg.model
                    else f"Set {ENV_MODEL} to an installed coding model."
                ),
                elapsed_s=time.perf_counter() - t_mod,
            )
        )
        return OllamaDiagnosticsReport(
            ready=False,
            host=cfg.host,
            model=cfg.model,
            enabled=True,
            installed_models=health.models,
            checks=tuple(checks),
            total_elapsed_s=time.perf_counter() - t_start,
        )

    checks.append(
        DiagnosticCheck(
            name="model_availability",
            ok=True,
            detail=f"Model {cfg.model!r} is installed",
            elapsed_s=time.perf_counter() - t_mod,
        )
    )

    if probe_generation:
        gen_check = _probe_generation(client)
        checks.append(gen_check)
        if not gen_check.ok:
            return OllamaDiagnosticsReport(
                ready=False,
                host=cfg.host,
                model=cfg.model,
                enabled=True,
                installed_models=health.models,
                checks=tuple(checks),
                total_elapsed_s=time.perf_counter() - t_start,
            )

    return OllamaDiagnosticsReport(
        ready=True,
        host=cfg.host,
        model=cfg.model,
        enabled=True,
        installed_models=health.models,
        checks=tuple(checks),
        total_elapsed_s=time.perf_counter() - t_start,
    )


def main() -> int:
    """CLI entry point for ``python -m nexus.ai_diagnostics``."""
    report = run_ollama_diagnostics()
    print(report.format())
    return 0 if report.ready else 1


if __name__ == "__main__":
    sys.exit(main())
