"""The ``active`` provider file and per-request change detection."""

from __future__ import annotations

import os
from pathlib import Path

from .config import Config
from .logging import RequestLog

_Stamp = tuple[int, int]


class SelectionError(Exception):
    """The active provider file is missing, empty, or names no configured provider."""


def path_for(config: Config) -> Path:
    """The ``active`` file sits next to the config that names the providers."""
    return config.path.parent / "active"


def read(path: Path) -> str:
    """Return the provider name on ``path``'s single line, or ``""``."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def write(path: Path, name: str) -> None:
    """Replace ``path`` with one line holding ``name``, mode 0600, atomically."""
    temporary = path.with_name(f".{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(descriptor, f"{name}\n".encode())
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


class Selector:
    """The active provider name, re-read when the file changed since last time.

    Constructing a selector touches no file. The first ``current()`` is a
    startup check and raises when the value is unusable; every later call
    keeps the last valid provider and warns once per distinct bad value.
    """

    def __init__(self, config: Config, path: Path, log: RequestLog) -> None:
        self.config = config
        self.path = path
        self.log = log
        self._name: str | None = None
        self._seen: _Stamp | None = None
        self._loaded = False
        self._warned: set[str] = set()

    def current(self) -> str:
        """Return the active provider name, applying a change if there was one."""
        stamp = self._stamp()
        if self._loaded and stamp == self._seen:
            return self._require_name()
        self._loaded = True
        self._seen = stamp
        value = read(self.path)
        if value in self.config.providers:
            self._name = value
            self._warned.clear()
            return value
        if self._name is not None:
            self._warn_once(value)
        return self._require_name(value)

    def _stamp(self) -> _Stamp | None:
        try:
            info = self.path.stat()
        except OSError:
            return None
        return info.st_mtime_ns, info.st_size

    def _require_name(self, bad: str | None = None) -> str:
        """Return the remembered provider, or report why there is none."""
        if self._name is None:
            raise self._startup_error(bad if bad is not None else read(self.path))
        return self._name

    def _warn_once(self, value: str) -> None:
        if value in self._warned:
            return
        self._warned.add(value)
        self.log.record(
            level="warning",
            event="selection",
            active=value,
            provider=self._name,
            message=f"ignoring active provider {value!r}; keeping {self._name}",
        )

    def _startup_error(self, value: str) -> SelectionError:
        if not value:
            state = "empty" if self.path.exists() else "missing"
            return SelectionError(
                f"{self.path}: the active provider file is {state};"
                " run: agent-router use <name>"
            )
        names = ", ".join(sorted(self.config.providers))
        return SelectionError(
            f"{self.path}: active provider {value!r} is not configured;"
            f" configured providers: {names}; run: agent-router use <name>"
        )
