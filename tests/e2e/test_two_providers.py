"""Two configured providers, switched through the active file while serving."""

from __future__ import annotations

import itertools
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from agent_router import auth, config, selection, service
from agent_router.logging import RequestLog

from .conftest import (
    MESSAGE,
    ServerThread,
    free_port,
    start_mock_openai_upstream,
    start_mock_upstream,
    write_private,
)

REQUEST_BODY = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 16,
    "messages": [{"role": "user", "content": "hello"}],
}

EXPECTED_OPENAI_MESSAGE = {
    "id": "chatcmpl-mock",
    "type": "message",
    "role": "assistant",
    "model": "openai-model",
    "content": [{"type": "text", "text": "hello from the mock"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 7, "output_tokens": 4},
}


def config_text(
    *,
    port: int,
    anthropic_url: str,
    both_openai_url: str,
    openai_only_url: str,
    keys: dict[str, str],
    log_path: Path,
) -> str:
    return f"""\
[server]
host = "127.0.0.1"
port = {port}

[providers.both]
api_key = "{keys["both"]}"
anthropic_base_url = "{anthropic_url}"
openai_base_url = "{both_openai_url}"

[providers.both.models]
"claude-*" = "both-model"

[providers.openai-only]
api_key = "{keys["openai-only"]}"
openai_base_url = "{openai_only_url}"

[providers.openai-only.models]
"claude-*" = "openai-model"

[logging]
level = "info"
path = "{log_path}"
"""


def post(port: int, token: str, model: str = "claude-sonnet-4-5") -> httpx.Response:
    return httpx.post(
        f"http://127.0.0.1:{port}/v1/messages",
        headers={"authorization": f"Bearer {token}"},
        json={**REQUEST_BODY, "model": model},
        timeout=10,
    )


_tick = itertools.count(1)


def set_active(path: Path, name: str) -> None:
    """Rewrite the active file and force a modification time distinct from the last.

    Change detection compares ``st_mtime_ns`` and the size, and two writes of
    the same length can land in one filesystem timestamp tick. A human running
    ``use`` cannot do that; a test can, so the helper makes each write distinct.
    """
    selection.write(path, name)
    stamp = time.time_ns() + next(_tick) * 1_000_000
    os.utime(path, ns=(stamp, stamp))


def test_switching_the_active_provider_needs_no_restart(tmp_path: Path) -> None:
    anthropic_mock = start_mock_upstream()
    both_openai_mock = start_mock_openai_upstream()
    openai_only_mock = start_mock_openai_upstream()
    keys = {
        name: f"provider-{secrets.token_urlsafe(16)}"
        for name in ("both", "openai-only")
    }
    port = free_port()
    log_path = tmp_path / "logs" / "agent-router.log"
    active_path = tmp_path / "active"
    server: ServerThread | None = None
    try:
        config_path = write_private(
            tmp_path / "config.toml",
            config_text(
                port=port,
                anthropic_url=anthropic_mock.base_url,
                both_openai_url=both_openai_mock.base_url,
                openai_only_url=openai_only_mock.base_url,
                keys=keys,
                log_path=log_path,
            ),
        )
        write_private(active_path, "both\n")
        loaded = config.load(config_path)
        token = auth.generate_token()
        app = service.create_app(loaded, token, RequestLog(loaded.logging.path))
        server = ServerThread(app, port=loaded.port).start()

        first = post(loaded.port, token)
        set_active(active_path, "openai-only")
        second = post(loaded.port, token)
        health = httpx.get(f"http://127.0.0.1:{loaded.port}/health", timeout=10).json()

        assert first.status_code == 200
        assert first.json() == MESSAGE
        assert len(anthropic_mock.recorder.requests) == 1
        recorded = anthropic_mock.recorder.requests[0]
        assert recorded.path == "/v1/messages"
        assert recorded.body["model"] == "both-model"
        assert recorded.headers["x-api-key"] == keys["both"]
        assert both_openai_mock.recorder.requests == []

        assert second.status_code == 200
        assert second.json() == EXPECTED_OPENAI_MESSAGE
        assert len(openai_only_mock.recorder.requests) == 1
        translated = openai_only_mock.recorder.requests[0]
        assert translated.path == "/v1/chat/completions"
        assert translated.body["model"] == "openai-model"
        assert translated.headers["authorization"] == f"Bearer {keys['openai-only']}"
        assert health["active"] == "openai-only"

        records = [json.loads(line) for line in log_path.read_text().splitlines()]
        requests = [record for record in records if "request_id" in record]
        assert [record["protocol"] for record in requests] == [
            "anthropic",
            "openai",
            None,
        ]
        assert [record["provider"] for record in requests[:2]] == [
            "both",
            "openai-only",
        ]
        contents = log_path.read_text()
        assert token not in contents
        for key in keys.values():
            assert key not in contents
    finally:
        if server is not None:
            server.stop()
        anthropic_mock.stop()
        both_openai_mock.stop()
        openai_only_mock.stop()


def test_a_request_in_flight_keeps_the_provider_it_started_with(
    tmp_path: Path,
) -> None:
    slow_anthropic = start_mock_upstream(delay=1.0)
    openai_only_mock = start_mock_openai_upstream()
    keys = {
        name: f"provider-{secrets.token_urlsafe(16)}"
        for name in ("both", "openai-only")
    }
    port = free_port()
    log_path = tmp_path / "logs" / "agent-router.log"
    active_path = tmp_path / "active"
    server: ServerThread | None = None
    try:
        config_path = write_private(
            tmp_path / "config.toml",
            config_text(
                port=port,
                anthropic_url=slow_anthropic.base_url,
                both_openai_url="https://both-openai.example.com",
                openai_only_url=openai_only_mock.base_url,
                keys=keys,
                log_path=log_path,
            ),
        )
        write_private(active_path, "both\n")
        loaded = config.load(config_path)
        token = auth.generate_token()
        app = service.create_app(loaded, token, RequestLog(loaded.logging.path))
        server = ServerThread(app, port=loaded.port).start()

        with ThreadPoolExecutor(max_workers=1) as pool:
            in_flight = pool.submit(post, loaded.port, token)
            deadline = time.monotonic() + 5
            while not slow_anthropic.recorder.requests:
                assert time.monotonic() < deadline, "the first request never arrived"
                time.sleep(0.01)
            # The router resolved the provider before it called upstream, so the
            # switch lands after that decision and before the first response.
            set_active(active_path, "openai-only")
            second = post(loaded.port, token)
            first = in_flight.result(timeout=10)

        assert first.status_code == 200
        assert first.json() == MESSAGE
        assert second.status_code == 200
        assert second.json() == EXPECTED_OPENAI_MESSAGE
        assert len(slow_anthropic.recorder.requests) == 1
        assert len(openai_only_mock.recorder.requests) == 1
        assert openai_only_mock.recorder.requests[0].body["model"] == "openai-model"

        records = [json.loads(line) for line in log_path.read_text().splitlines()]
        providers = [
            record["provider"]
            for record in records
            if record.get("model") == "claude-sonnet-4-5"
        ]
        assert providers == ["openai-only", "both"]
    finally:
        if server is not None:
            server.stop()
        slow_anthropic.stop()
        openai_only_mock.stop()


def test_a_bad_active_value_keeps_the_last_provider_and_answers(
    tmp_path: Path,
) -> None:
    upstream = start_mock_upstream()
    api_key = "provider-" + secrets.token_urlsafe(16)
    port = free_port()
    log_path = tmp_path / "logs" / "agent-router.log"
    active_path = tmp_path / "active"
    server: ServerThread | None = None
    try:
        config_path = write_private(
            tmp_path / "config.toml",
            config_text(
                port=port,
                anthropic_url=upstream.base_url,
                both_openai_url="https://both-openai.example.com",
                openai_only_url="https://openai-only.example.com",
                keys={"both": api_key, "openai-only": f"other-{api_key}"},
                log_path=log_path,
            ),
        )
        write_private(active_path, "both\n")
        loaded = config.load(config_path)
        token = auth.generate_token()
        app = service.create_app(loaded, token, RequestLog(loaded.logging.path))
        server = ServerThread(app, port=loaded.port).start()

        for index, value in enumerate(("typo\n", "typo\n", "", None)):
            if value is None:
                active_path.unlink()
            else:
                set_active(active_path, value.strip())
            response = post(loaded.port, token)
            assert response.status_code == 200, index
            assert response.json() == MESSAGE

        assert len(upstream.recorder.requests) == 4

        records = [json.loads(line) for line in log_path.read_text().splitlines()]
        warnings = [
            record
            for record in records
            if record.get("level") == "warning" and record.get("event") == "selection"
        ]
        assert [warning["active"] for warning in warnings] == ["typo", ""]
        assert all(warning["provider"] == "both" for warning in warnings)
    finally:
        if server is not None:
            server.stop()
        upstream.stop()
