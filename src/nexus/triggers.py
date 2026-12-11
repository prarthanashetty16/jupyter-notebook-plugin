"""When NEXUS proactively surfaces an optimization opportunity for a cell, before it runs.

The decision uses only the pre-execution prediction (never a measurement) and never contacts
Ollama: it names the reason and the next command. AI generation happens only when the user asks
(``%nexus optimize``), so a notebook does not send one request per cell.

Threshold semantics are deliberately conservative about what is known: for a fully covered cell the
RAM threshold compares the *expected* peak; for a partially covered cell only the covered part's
lower bound is known, so the opportunity fires only when that lower bound alone exceeds the threshold.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from nexus.render import human_bytes

_SIZE = re.compile(r"^\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>[kKmMgGtT]?)(?:i?[bB])?\s*$")
_UNITS = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}
_DURATION = re.compile(r"^\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>ms|s|m|min|h)?\s*$")
_SECONDS = {"ms": 0.001, "s": 1.0, None: 1.0, "m": 60.0, "min": 60.0, "h": 3600.0}


def parse_size(text: str) -> int:
    """``"500MB"``, ``"2 GB"``, ``"1.5g"`` -> bytes (binary units). Raises ValueError."""
    m = _SIZE.match(text)
    if not m:
        raise ValueError(f"not a size: {text!r} (examples: 500MB, 2GB)")
    return int(float(m["num"]) * _UNITS[m["unit"].lower()])


def parse_duration(text: str) -> float:
    """``"10s"``, ``"500ms"``, ``"2m"`` -> seconds. Raises ValueError."""
    m = _DURATION.match(text)
    if not m:
        raise ValueError(f"not a duration: {text!r} (examples: 500ms, 10s, 2m)")
    return float(m["num"]) * _SECONDS[m["unit"]]


@dataclass(frozen=True, kw_only=True)
class TriggerConfig:
    """Which predictions surface an optimization opportunity (and which UNKNOWNs are shown)."""

    on_high_risk: bool = True
    on_warn: bool = True
    ram_threshold: int | None = None  # bytes
    time_threshold: float | None = None  # seconds
    show_unknown: bool = True  # an UNKNOWN verdict is shown, so silence never reads as "safe"
    on_rejected_stats: bool = True  # Tier 1 statistics contradicted the shown estimate

    def describe(self) -> str:
        parts = [
            f"HIGH_RISK {'on' if self.on_high_risk else 'off'}",
            f"WARN {'on' if self.on_warn else 'off'}",
            f"RAM > {human_bytes(self.ram_threshold)}"
            if self.ram_threshold
            else "RAM threshold off",
            f"time > {self.time_threshold:g} s" if self.time_threshold else "time threshold off",
            f"show UNKNOWN {'on' if self.show_unknown else 'off'}",
            f"rejected statistics {'on' if self.on_rejected_stats else 'off'}",
        ]
        return "[nexus] optimization triggers: " + ", ".join(parts)

    def updated(self, words: list[str]) -> TriggerConfig:
        """Apply ``%nexus trigger ...`` arguments. Raises ValueError on bad input."""
        if words == ["off"]:
            return replace(
                self, on_high_risk=False, on_warn=False, ram_threshold=None, time_threshold=None
            )
        if words == ["reset"]:
            return TriggerConfig()
        if len(words) != 2:
            raise ValueError(
                "expected: trigger high|warn|unknown|stats on|off, ram|time <value>|off"
            )
        key, value = words
        flag = {"on": True, "off": False}.get(value)
        if key in ("high", "warn", "unknown", "stats"):
            if flag is None:
                raise ValueError(f"expected on|off after {key!r}")
            field = {
                "high": "on_high_risk",
                "warn": "on_warn",
                "unknown": "show_unknown",
                "stats": "on_rejected_stats",
            }[key]
            return replace(self, **{field: flag})
        if key == "ram":
            return replace(self, ram_threshold=None if value == "off" else parse_size(value))
        if key == "time":
            return replace(self, time_threshold=None if value == "off" else parse_duration(value))
        raise ValueError(f"unknown trigger {key!r}")


@dataclass(frozen=True, kw_only=True)
class Opportunity:
    """An optimization opportunity surfaced for one analysed cell (prediction-based)."""

    cell_seq: int
    source_hash: str
    reasons: tuple[str, ...]

    def format(self) -> str:
        return (
            "[nexus] optimization opportunity (before execution): "
            + "; ".join(self.reasons)
            + "\n  next: %nexus suggestions (rule-based, re-estimated) | "
            "%nexus optimize (AI alternative via Ollama, validated, never executed)"
        )


def predicted_time_expected(report: Any) -> float | None:
    """Sum of the covered operations' expected time (seconds); None without estimates."""
    estimates = getattr(report, "estimates", None) or []
    if not estimates:
        return None
    return float(sum(item.estimate.time_expected for item in estimates))


def evaluate(
    config: TriggerConfig, report: Any, risk: Any, *, cell_seq: int, source_hash: str
) -> Opportunity | None:
    """The opportunity this prediction triggers under ``config``, or None."""
    if report is None or risk is None or not report.ops:
        return None
    reasons: list[str] = []
    level = risk.risk.value
    if level == "HIGH_RISK" and config.on_high_risk:
        reasons.append("risk is HIGH_RISK")
    elif level == "WARN" and config.on_warn:
        reasons.append("risk is WARN")
    reasons.extend(_threshold_reasons(config, report, risk))
    if config.on_rejected_stats:
        from nexus.coverage import rejected_statistics

        if rejected_statistics(report):
            reasons.append(
                "data statistics contradict the estimate (rejected by the sanity guard), so the "
                "verdict may be far too optimistic"
            )
    if not reasons:
        return None
    return Opportunity(cell_seq=cell_seq, source_hash=source_hash, reasons=tuple(reasons))


def _threshold_reasons(config: TriggerConfig, report: Any, risk: Any) -> list[str]:
    reasons: list[str] = []
    if config.ram_threshold and risk.ram_expected is not None:
        ram = (risk.ram_low or 0) if risk.partial else risk.ram_expected
        if ram > config.ram_threshold:
            what = "covered part alone is at least" if risk.partial else "expected peak"
            reasons.append(
                f"{what} {human_bytes(ram)} > threshold {human_bytes(config.ram_threshold)}"
            )
    if config.time_threshold:
        t = predicted_time_expected(report)
        if t is not None and t > config.time_threshold:
            what = "covered part alone is about" if risk.partial else "expected time"
            reasons.append(f"{what} {t:.1f} s > threshold {config.time_threshold:g} s")
    return reasons
