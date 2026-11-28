"""Metadata-only JSONL request logging and one shared redactor."""

from __future__ import annotations

import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}

# Header values first, so a whole credential-bearing line is removed even when
# its value does not look like a known token format.
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(authorization|x-api-key)\s*:\s*.*"), r"\1: [REDACTED]"),
    (re.compile(r"(?i)\bBearer\s+\S+"), "Bearer [REDACTED]"),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"sk-[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED]"),
    (re.compile(r"ghp_[A-Za-z0-9]+"), "[REDACTED]"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]+"), "[REDACTED]"),
    (re.compile(r"AIza[0-9A-Za-z_-]+"), "[REDACTED]"),
)


def redact(text: str) -> str:
    """Replace credential-shaped values and ``Bearer`` tokens."""
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


class RequestLog:
    """Append metadata records to a private JSONL file."""

    def __init__(self, path: Path, level: str = "info") -> None:
        self.path = path
        self.threshold = _LEVELS.get(level.lower(), _LEVELS["info"])
        created = not path.parent.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        if created:
            path.parent.chmod(0o700)
        path.touch(exist_ok=True)
        path.chmod(0o600)
        self._lock = threading.Lock()

    def record(self, *, level: str = "info", **fields: Any) -> None:
        """Append one record, redacting every string value."""
        if _LEVELS.get(level, _LEVELS["info"]) < self.threshold:
            return
        entry: dict[str, object] = {
            "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": level,
        }
        for key, value in fields.items():
            entry[key] = redact(value) if isinstance(value, str) else value
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        with self._lock, self.path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
            file.flush()

    def event(self, name: str, **fields: Any) -> None:
        """Append a lifecycle record such as startup or shutdown."""
        self.record(event=name, **fields)

    def close(self) -> None:
        """Flush and release the sink. Records are flushed as they are written."""
