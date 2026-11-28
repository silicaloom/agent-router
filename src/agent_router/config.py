"""Load and validate the TOML configuration.

The validator reports ``file:field.path`` and never includes the offending
value, so a bad ``api_key`` cannot leak through an error message.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_LOG_LEVELS = ("debug", "info", "warning", "error")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MISSING = object()


class ConfigError(Exception):
    """The configuration file cannot be loaded or is invalid."""


@dataclass(frozen=True)
class Provider:
    """One third-party upstream and the endpoints it exposes."""

    name: str
    api_key: str
    anthropic_base_url: str | None = None
    openai_base_url: str | None = None

    def anthropic_messages_url(self) -> str:
        """The Anthropic Messages endpoint for this provider."""
        return self._anthropic_url("/messages")

    def anthropic_count_tokens_url(self) -> str:
        """The Anthropic token-count endpoint for this provider."""
        return self._anthropic_url("/messages/count_tokens")

    def openai_chat_completions_url(self) -> str:
        """The Chat Completions endpoint for this provider."""
        if self.openai_base_url is None:
            raise ValueError(f"provider {self.name} has no openai_base_url")
        if self.openai_base_url.endswith("/v1"):
            return f"{self.openai_base_url}/chat/completions"
        return f"{self.openai_base_url}/v1/chat/completions"

    def _anthropic_url(self, suffix: str) -> str:
        if self.anthropic_base_url is None:
            raise ValueError(f"provider {self.name} has no anthropic_base_url")
        if self.anthropic_base_url.endswith("/v1"):
            return f"{self.anthropic_base_url}{suffix}"
        return f"{self.anthropic_base_url}/v1{suffix}"


@dataclass(frozen=True)
class Route:
    """A model pattern mapped to a provider and an upstream model."""

    pattern: str
    provider: str
    model: str


@dataclass(frozen=True)
class LoggingConfig:
    """Where and how much the request log records."""

    level: str
    path: Path


@dataclass(frozen=True)
class Config:
    """The validated configuration for one server run."""

    path: Path
    host: str
    port: int
    providers: dict[str, Provider]
    routes: dict[str, Route]
    logging: LoggingConfig
    timeout_seconds: float = 120.0
    max_body_bytes: int = 32 * 1024 * 1024


def load(path: Path) -> Config:
    """Load ``path``, expand environment references, and validate every field."""
    if not path.is_file():
        raise ConfigError(f"{path}: config file not found")
    _require_private_config(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"{path}: config file cannot be read") from None
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: invalid TOML: {error}") from None

    _reject_unknown(data, {"server", "providers", "routes", "logging"}, path, "")
    for required in ("server", "providers", "routes"):
        if required not in data:
            raise ConfigError(f"{path}:{required}: required table is missing")

    host, port, timeout_seconds, max_body_bytes = _server(data["server"], path)
    providers = _providers(data["providers"], path)
    routes = _routes(data["routes"], providers, path)
    logging = _logging(data.get("logging", {}), path)
    return Config(
        path=path,
        host=host,
        port=port,
        providers=providers,
        routes=routes,
        logging=logging,
        timeout_seconds=timeout_seconds,
        max_body_bytes=max_body_bytes,
    )


def _require_private_config(path: Path) -> None:
    try:
        mode = path.stat().st_mode
    except OSError:
        raise ConfigError(f"{path}: config file cannot be read") from None
    if mode & 0o077:
        raise ConfigError(
            f"{path}: config file is accessible to group or others;"
            f" run: chmod 600 {path}"
        )


def _server(value: Any, path: Path) -> tuple[str, int, float, int]:
    server = _table(value, "server", path)
    _reject_unknown(
        server, {"host", "port", "timeout_seconds", "max_body_bytes"}, path, "server"
    )

    host = server.get("host", "127.0.0.1")
    if not isinstance(host, str):
        raise ConfigError(f"{path}:server.host: expected a string")
    if host not in _LOOPBACK_HOSTS:
        raise ConfigError(
            f"{path}:server.host: must be a loopback address"
            " (127.0.0.1, ::1, or localhost)"
        )

    port = server.get("port", _MISSING)
    if port is _MISSING:
        raise ConfigError(f"{path}:server.port: required")
    if isinstance(port, bool) or not isinstance(port, int):
        raise ConfigError(f"{path}:server.port: expected an integer")
    if not 1 <= port <= 65535:
        raise ConfigError(f"{path}:server.port: must be between 1 and 65535")

    timeout = server.get("timeout_seconds", 120.0)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ConfigError(f"{path}:server.timeout_seconds: expected a number")
    if timeout <= 0:
        raise ConfigError(f"{path}:server.timeout_seconds: must be greater than zero")

    max_body = server.get("max_body_bytes", 32 * 1024 * 1024)
    if isinstance(max_body, bool) or not isinstance(max_body, int):
        raise ConfigError(f"{path}:server.max_body_bytes: expected an integer")
    if max_body <= 0:
        raise ConfigError(f"{path}:server.max_body_bytes: must be greater than zero")

    return host, port, float(timeout), max_body


def _providers(value: Any, path: Path) -> dict[str, Provider]:
    provider_tables = _table(value, "providers", path)
    if not provider_tables:
        raise ConfigError(f"{path}:providers: at least one provider is required")

    providers: dict[str, Provider] = {}
    for name, value in provider_tables.items():
        field = f"providers.{name}"
        table = _table(value, field, path)
        _reject_unknown(
            table, {"api_key", "anthropic_base_url", "openai_base_url"}, path, field
        )

        api_key = table.get("api_key", _MISSING)
        if api_key is _MISSING:
            raise ConfigError(f"{path}:{field}.api_key: required")
        if not isinstance(api_key, str):
            raise ConfigError(f"{path}:{field}.api_key: expected a string")
        expanded = _expand_api_key(api_key, path, f"{field}.api_key")

        anthropic = _base_url(table, "anthropic_base_url", path, field)
        openai = _base_url(table, "openai_base_url", path, field)
        if anthropic is None and openai is None:
            raise ConfigError(
                f"{path}:{field}: requires anthropic_base_url or openai_base_url"
            )
        providers[name] = Provider(
            name=name,
            api_key=expanded,
            anthropic_base_url=anthropic,
            openai_base_url=openai,
        )
    return providers


def _routes(value: Any, providers: dict[str, Provider], path: Path) -> dict[str, Route]:
    route_tables = _table(value, "routes", path)
    if not route_tables:
        raise ConfigError(f"{path}:routes: at least one route is required")

    routes: dict[str, Route] = {}
    for pattern, value in route_tables.items():
        field = f"routes.{pattern}"
        table = _table(value, field, path)
        _reject_unknown(table, {"provider", "model"}, path, field)
        if not pattern:
            raise ConfigError(f"{path}:{field}: route pattern must not be empty")

        provider = table.get("provider", _MISSING)
        if provider is _MISSING:
            raise ConfigError(f"{path}:{field}.provider: required")
        if not isinstance(provider, str) or not provider:
            raise ConfigError(f"{path}:{field}.provider: expected a non-empty string")
        if provider not in providers:
            raise ConfigError(f"{path}:{field}.provider: unknown provider")

        model = table.get("model", _MISSING)
        if model is _MISSING:
            raise ConfigError(f"{path}:{field}.model: required")
        if not isinstance(model, str) or not model:
            raise ConfigError(f"{path}:{field}.model: expected a non-empty string")

        routes[pattern] = Route(pattern=pattern, provider=provider, model=model)
    return routes


def _logging(value: Any, path: Path) -> LoggingConfig:
    table = _table(value, "logging", path)
    _reject_unknown(table, {"level", "path"}, path, "logging")

    level = table.get("level", "info")
    if not isinstance(level, str):
        raise ConfigError(f"{path}:logging.level: expected a string")
    level = level.lower()
    if level not in _LOG_LEVELS:
        raise ConfigError(
            f"{path}:logging.level: must be one of debug, info, warning, error"
        )

    log_path = table.get("path")
    if log_path is None:
        location = Path.home() / ".agent-router" / "logs" / "agent-router.log"
    elif isinstance(log_path, str) and log_path:
        location = Path(log_path).expanduser()
    else:
        raise ConfigError(f"{path}:logging.path: expected a non-empty string")
    return LoggingConfig(level=level, path=location)


def _expand_api_key(value: str, path: Path, field: str) -> str:
    if value.startswith("${") and value.endswith("}"):
        name = value[2:-1]
        if not _ENV_NAME.fullmatch(name):
            raise ConfigError(
                f"{path}:{field}: must be a literal or ${{ENV_VAR}} reference"
            )
        resolved = os.environ.get(name)
        if not resolved:
            raise ConfigError(f"{path}:{field}: environment variable {name} is not set")
        return resolved
    if "$" in value:
        raise ConfigError(
            f"{path}:{field}: must be a literal or ${{ENV_VAR}} reference"
        )
    if not value:
        raise ConfigError(f"{path}:{field}: must not be empty")
    return value


def _base_url(table: dict[str, Any], key: str, path: Path, field: str) -> str | None:
    if key not in table:
        return None
    value = table[key]
    if not isinstance(value, str):
        raise ConfigError(f"{path}:{field}.{key}: expected a string")
    parts = urlsplit(value)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or parts.hostname is None
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ConfigError(
            f"{path}:{field}.{key}: must be an absolute http(s) URL with a host"
            " and no userinfo, query, or fragment"
        )
    return value.rstrip("/")


def _table(value: Any, field: str, path: Path) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{path}:{field}: expected a table")
    return value


def _reject_unknown(
    table: dict[str, Any], allowed: set[str], path: Path, prefix: str
) -> None:
    for key in table:
        if key not in allowed:
            field = f"{prefix}.{key}" if prefix else key
            raise ConfigError(f"{path}:{field}: unknown field")
