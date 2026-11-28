from __future__ import annotations

import json
import stat
from pathlib import Path

from agent_router.logging import RequestLog, redact

BEARER = "Bearer " + "abc123"
SK_KEY = "sk-" + "live_123"
ANTHROPIC_KEY = "sk-ant-" + "api03-secret"
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"


def test_redact_replaces_bearer_and_credential_shapes() -> None:
    for value in (BEARER, SK_KEY, ANTHROPIC_KEY, AWS_KEY):
        redacted = redact(value)
        assert "[REDACTED]" in redacted
        assert value.split()[-1] not in redacted

    text = f"Authorization: {BEARER} and {SK_KEY}"
    redacted = redact(text)
    assert "abc123" not in redacted
    assert "live_123" not in redacted
    assert "[REDACTED]" in redacted


def test_redact_replaces_header_values() -> None:
    redacted = redact(f"x-api-key: {ANTHROPIC_KEY}")

    assert "[REDACTED]" in redacted
    assert "api03-secret" not in redacted


def test_record_appends_jsonl_and_creates_private_paths(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "agent-router.log"
    log = RequestLog(path, level="info")

    log.record(
        request_id="request-1",
        model="claude-sonnet-4-5",
        provider="first",
        protocol="anthropic",
        status=200,
        duration_ms=12.5,
    )
    log.record(request_id="request-2", status=400, duration_ms=1.0)

    lines = path.read_text().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["request_id"] == "request-1"
    assert first["model"] == "claude-sonnet-4-5"
    assert first["provider"] == "first"
    assert first["protocol"] == "anthropic"
    assert first["status"] == 200
    assert first["duration_ms"] == 12.5
    assert "time" in first
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_record_redacts_string_values(tmp_path: Path) -> None:
    path = tmp_path / "agent-router.log"
    log = RequestLog(path, level="info")

    log.record(
        request_id="request-1",
        status=502,
        error=f"upstream said {SK_KEY}",
    )

    contents = path.read_text()
    assert "live_123" not in contents
    assert "[REDACTED]" in contents


def test_level_filters_records(tmp_path: Path) -> None:
    path = tmp_path / "agent-router.log"
    log = RequestLog(path, level="warning")

    log.record(level="info", request_id="hidden")
    log.record(level="warning", request_id="shown")

    contents = path.read_text()
    assert "hidden" not in contents
    assert "shown" in contents


def test_startup_event_is_a_jsonl_record(tmp_path: Path) -> None:
    path = tmp_path / "agent-router.log"
    log = RequestLog(path, level="info")

    log.event("startup", version="0.1.0", listener="http://127.0.0.1:8787")

    record = json.loads(path.read_text())
    assert record["event"] == "startup"
    assert record["version"] == "0.1.0"
    assert record["listener"] == "http://127.0.0.1:8787"
