"""Optional local Ollama configuration and stdlib HTTP client.

Ollama is disabled by default (``NEXUS_OLLAMA_ENABLED=false``) and uses only the
Python standard library so NEXUS adds no mandatory dependency and makes zero network
requests during import or ordinary cell execution.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

ENV_ENABLED = "NEXUS_OLLAMA_ENABLED"
ENV_HOST = "NEXUS_OLLAMA_HOST"
ENV_MODEL = "NEXUS_OLLAMA_MODEL"
ENV_TIMEOUT = "NEXUS_OLLAMA_TIMEOUT"
ENV_MAX_TOKENS = "NEXUS_OLLAMA_MAX_TOKENS"
ENV_NUM_CTX = "NEXUS_OLLAMA_NUM_CTX"

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_TIMEOUT_S = 120.0
# Generation limits. Without them Ollama generates until the model stops (no output cap) inside the
# model's default context window, which silently truncates a large prompt and makes a 7B model on
# CPU run past the timeout. The optimizer sizes num_ctx to the prompt, capped by ``num_ctx``.
DEFAULT_MAX_TOKENS = 1024
DEFAULT_NUM_CTX = 8192
MAX_RESPONSE_BYTES = 1_048_576  # 1 MiB ceiling so malformed/runaway responses cannot exhaust RAM

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"", "0", "false", "no", "off"})


class OllamaError(Exception):
    """Base error for Ollama configuration, connectivity, and protocol failures."""


class OllamaConfigError(OllamaError):
    """Invalid Ollama configuration (host URL, timeout, or missing model)."""


class OllamaDisabledError(OllamaError):
    """Raised when an Ollama operation is attempted while Ollama is disabled."""


class OllamaConnectionError(OllamaError):
    """Ollama server is unreachable or refused the connection."""


class OllamaTimeoutError(OllamaError):
    """Ollama request exceeded the configured timeout."""


class OllamaModelNotFoundError(OllamaError):
    """The requested model is not installed on the Ollama server."""


class OllamaResponseError(OllamaError):
    """Ollama returned a non-200 status or invalid/unexpected JSON payload."""


def _parse_bool(raw: str | None, *, default: bool = False) -> bool:
    if raw is None:
        return default
    norm = raw.strip().lower()
    if norm in _TRUTHY:
        return True
    if norm in _FALSY:
        return False
    raise OllamaConfigError(f"Invalid boolean value for {ENV_ENABLED}: {raw!r}")


def _validate_host(raw: str) -> str:
    host = raw.strip().rstrip("/")
    if not host:
        raise OllamaConfigError(f"{ENV_HOST} must not be empty")
    parsed = urllib.parse.urlparse(host)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise OllamaConfigError(f"Invalid {ENV_HOST} URL: {raw!r}")
    return host


def _parse_positive_int(raw: str | None, name: str, *, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise OllamaConfigError(f"Invalid {name} value: {raw!r}") from exc
    if value <= 0:
        raise OllamaConfigError(f"{name} must be a positive integer, got {raw!r}")
    return value


def _parse_timeout(raw: str | None, *, default: float = DEFAULT_TIMEOUT_S) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise OllamaConfigError(f"Invalid {ENV_TIMEOUT} value: {raw!r}") from exc
    if value <= 0 or value != value:  # reject <= 0 and NaN
        raise OllamaConfigError(f"{ENV_TIMEOUT} must be a positive number, got {raw!r}")
    return value


@dataclass(frozen=True, kw_only=True)
class OllamaConfig:
    """Configuration for connecting to a local Ollama instance."""

    enabled: bool = False
    host: str = DEFAULT_HOST
    model: str = ""
    timeout: float = DEFAULT_TIMEOUT_S
    max_tokens: int = DEFAULT_MAX_TOKENS  # cap on generated tokens (Ollama ``num_predict``)
    num_ctx: int = DEFAULT_NUM_CTX  # upper bound on the context window requested

    def __post_init__(self) -> None:
        object.__setattr__(self, "host", _validate_host(self.host))
        object.__setattr__(self, "model", self.model.strip())
        if self.timeout <= 0 or self.timeout != self.timeout:
            raise OllamaConfigError(f"timeout must be positive, got {self.timeout!r}")
        if self.max_tokens <= 0 or self.num_ctx <= 0:
            raise OllamaConfigError("max_tokens and num_ctx must be positive")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> OllamaConfig:
        """Load Ollama configuration from environment variables."""
        source = os.environ if env is None else env
        enabled = _parse_bool(source.get(ENV_ENABLED), default=False)
        host_raw = source.get(ENV_HOST)
        host = DEFAULT_HOST if host_raw is None or not host_raw.strip() else host_raw
        model = (source.get(ENV_MODEL) or "").strip()
        timeout = _parse_timeout(source.get(ENV_TIMEOUT), default=DEFAULT_TIMEOUT_S)
        max_tokens = _parse_positive_int(
            source.get(ENV_MAX_TOKENS), ENV_MAX_TOKENS, default=DEFAULT_MAX_TOKENS
        )
        num_ctx = _parse_positive_int(source.get(ENV_NUM_CTX), ENV_NUM_CTX, default=DEFAULT_NUM_CTX)
        return cls(
            enabled=enabled,
            host=host,
            model=model,
            timeout=timeout,
            max_tokens=max_tokens,
            num_ctx=num_ctx,
        )

    @property
    def is_configured(self) -> bool:
        """True when Ollama is enabled and a non-empty model name is set."""
        return self.enabled and bool(self.model)


@dataclass(frozen=True, kw_only=True)
class OllamaHealth:
    """Result of probing the local Ollama server."""

    ok: bool
    host: str
    models: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True, kw_only=True)
class ModelAvailability:
    """Result of checking whether a configured model is installed in Ollama."""

    available: bool
    model: str
    installed_models: tuple[str, ...] = ()
    reason: str | None = None


def _model_matches(installed: str, target: str) -> bool:
    if installed == target:
        return True
    return ":" not in target and installed == f"{target}:latest"


class OllamaClient:
    """Lightweight stdlib HTTP client for the local Ollama REST API."""

    def __init__(self, config: OllamaConfig | None = None) -> None:
        self._config = config if config is not None else OllamaConfig.from_env()

    @property
    def config(self) -> OllamaConfig:
        return self._config

    def _require_enabled(self) -> None:
        if not self._config.enabled:
            raise OllamaDisabledError(
                f"Ollama integration is disabled ({ENV_ENABLED}=false)"
            )

    def _send_request(
        self, req: urllib.request.Request, path: str, timeout: float
    ) -> bytes:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if status < 200 or status >= 300:
                    raise OllamaResponseError(f"Ollama returned HTTP {status} for {path}")
                return resp.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read(4096).decode("utf-8", errors="replace")
            except Exception:
                pass
            if exc.code == 404 or "not found" in body.lower():
                raise OllamaModelNotFoundError(
                    f"Ollama resource/model not found (HTTP {exc.code}): {body or exc.reason}"
                ) from exc
            raise OllamaResponseError(
                f"Ollama HTTP {exc.code} for {path}: {body or exc.reason}"
            ) from exc
        except TimeoutError as exc:
            raise OllamaTimeoutError(
                f"Ollama request to {path} timed out after {timeout:.1f}s"
            ) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise OllamaTimeoutError(
                    f"Ollama request to {path} timed out after {timeout:.1f}s"
                ) from exc
            raise OllamaConnectionError(
                f"Could not connect to Ollama at {self._config.host}: {exc.reason}"
            ) from exc
        except OSError as exc:
            raise OllamaConnectionError(
                f"Could not connect to Ollama at {self._config.host}: {exc}"
            ) from exc

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        effective_timeout = (
            self._config.timeout if timeout is None else min(timeout, self._config.timeout)
        )
        if effective_timeout <= 0:
            raise OllamaConfigError("timeout must be positive")
        url = f"{self._config.host}{path}"
        data: bytes | None = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        raw = self._send_request(req, path, effective_timeout)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise OllamaResponseError(
                f"Ollama response exceeded {MAX_RESPONSE_BYTES} byte limit"
            )
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OllamaResponseError(f"Ollama returned invalid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise OllamaResponseError(
                f"Expected JSON object from Ollama, got {type(parsed).__name__}"
            )
        return parsed

    def list_models(self) -> list[str]:
        """Return the names of models installed in the local Ollama instance."""
        data = self._request_json("GET", "/api/tags")
        models_raw = data.get("models")
        if models_raw is None:
            return []
        if not isinstance(models_raw, list):
            raise OllamaResponseError("Ollama /api/tags 'models' field is not a list")
        names: list[str] = []
        for entry in models_raw:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                name = entry["name"].strip()
                if name:
                    names.append(name)
        return names

    def health_check(self) -> OllamaHealth:
        """Check whether Ollama is enabled, reachable, and responding."""
        if not self._config.enabled:
            return OllamaHealth(
                ok=False,
                host=self._config.host,
                error=f"Ollama is disabled ({ENV_ENABLED}=false)",
            )
        try:
            models = tuple(self.list_models())
        except OllamaError as exc:
            return OllamaHealth(ok=False, host=self._config.host, error=str(exc))
        return OllamaHealth(ok=True, host=self._config.host, models=models)

    def check_model(self, model: str | None = None) -> ModelAvailability:
        """Verify that ``model`` (or the configured model) is installed in Ollama."""
        target = (self._config.model if model is None else model).strip()
        if not self._config.enabled:
            return ModelAvailability(
                available=False,
                model=target,
                reason=f"Ollama is disabled ({ENV_ENABLED}=false)",
            )
        if not target:
            return ModelAvailability(
                available=False,
                model="",
                reason=f"No Ollama model configured ({ENV_MODEL} is empty)",
            )
        try:
            installed = tuple(self.list_models())
        except OllamaError as exc:
            return ModelAvailability(available=False, model=target, reason=str(exc))
        if any(_model_matches(m, target) for m in installed):
            return ModelAvailability(available=True, model=target, installed_models=installed)
        return ModelAvailability(
            available=False,
            model=target,
            installed_models=installed,
            reason=f"Model {target!r} is not installed in Ollama",
        )

    def is_model_available(self, model: str | None = None) -> bool:
        """Boolean convenience wrapper around :meth:`check_model`."""
        return self.check_model(model).available

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        format_schema: dict[str, Any] | str | None = "json",
        options: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a non-streaming ``/api/chat`` request and return the parsed JSON response."""
        self._require_enabled()
        target = (self._config.model if model is None else model).strip()
        if not target:
            raise OllamaConfigError(f"No Ollama model configured ({ENV_MODEL} is empty)")
        payload: dict[str, Any] = {
            "model": target,
            "messages": messages,
            "stream": False,
        }
        if format_schema is not None:
            payload["format"] = format_schema
        if options is not None:
            payload["options"] = options
        return self._request_json("POST", "/api/chat", payload, timeout=timeout)
