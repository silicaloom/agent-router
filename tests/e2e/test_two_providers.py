from __future__ import annotations

import json
import secrets
from pathlib import Path

import httpx

from agent_router import auth, config, service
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
    path: Path,
    *,
    port: int,
    anthropic_url: str,
    both_openai_url: str,
    openai_only_url: str,
    keys: dict[str, str],
) -> str:
    return f"""\
[server]
host = "127.0.0.1"
port = {port}

[providers.both]
api_key = "{keys["both"]}"
anthropic_base_url = "{anthropic_url}"
openai_base_url = "{both_openai_url}"

[providers.openai-only]
api_key = "{keys["openai-only"]}"
openai_base_url = "{openai_only_url}"

[routes."claude-both"]
provider = "both"
model = "both-model"

[routes."claude-openai"]
provider = "openai-only"
model = "openai-model"

[logging]
level = "info"
path = "{path}"
"""


def post(port: int, token: str, model: str) -> httpx.Response:
    return httpx.post(
        f"http://127.0.0.1:{port}/v1/messages",
        headers={"authorization": f"Bearer {token}"},
        json={**REQUEST_BODY, "model": model},
        timeout=10,
    )


def test_two_providers_from_configuration_use_both_paths(tmp_path: Path) -> None:
    anthropic_mock = start_mock_upstream()
    both_openai_mock = start_mock_openai_upstream()
    openai_only_mock = start_mock_openai_upstream()
    keys = {
        name: f"provider-{secrets.token_urlsafe(16)}"
        for name in ("both", "openai-only")
    }
    port = free_port()
    log_path = tmp_path / "logs" / "agent-router.log"
    server: ServerThread | None = None
    try:
        config_path = write_private(
            tmp_path / "config.toml",
            config_text(
                log_path,
                port=port,
                anthropic_url=anthropic_mock.base_url,
                both_openai_url=both_openai_mock.base_url,
                openai_only_url=openai_only_mock.base_url,
                keys=keys,
            ),
        )
        loaded = config.load(config_path)
        token = auth.generate_token()
        logger = RequestLog(loaded.logging.path)
        app = service.create_app(loaded, token, logger)
        server = ServerThread(app, port=loaded.port).start()

        both = post(loaded.port, token, "claude-both")
        openai = post(loaded.port, token, "claude-openai")

        assert both.status_code == 200
        assert both.json() == MESSAGE
        assert len(anthropic_mock.recorder.requests) == 1
        recorded = anthropic_mock.recorder.requests[0]
        assert recorded.path == "/v1/messages"
        assert recorded.body["model"] == "both-model"
        assert recorded.headers["x-api-key"] == keys["both"]
        assert both_openai_mock.recorder.requests == []

        assert openai.status_code == 200
        assert openai.json() == EXPECTED_OPENAI_MESSAGE
        assert len(openai_only_mock.recorder.requests) == 1
        translated = openai_only_mock.recorder.requests[0]
        assert translated.path == "/v1/chat/completions"
        assert translated.body["model"] == "openai-model"
        assert translated.headers["authorization"] == f"Bearer {keys['openai-only']}"

        records = [
            json.loads(line) for line in loaded.logging.path.read_text().splitlines()
        ]
        assert [record["protocol"] for record in records] == ["anthropic", "openai"]
        assert [record["provider"] for record in records] == [
            "both",
            "openai-only",
        ]
        contents = loaded.logging.path.read_text()
        assert token not in contents
        for key in keys.values():
            assert key not in contents
    finally:
        if server is not None:
            server.stop()
        anthropic_mock.stop()
        both_openai_mock.stop()
        openai_only_mock.stop()
