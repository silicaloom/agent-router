from __future__ import annotations

import secrets
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from agent_router import auth, config, service
from agent_router.logging import RequestLog

MESSAGE = {
    "id": "msg_mock",
    "type": "message",
    "role": "assistant",
    "model": "upstream-model",
    "content": [{"type": "text", "text": "hello from the mock"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 3, "output_tokens": 2},
}


class ServerThread:
    """A uvicorn server on an ephemeral loopback port, in a thread."""

    def __init__(self, app: Any, port: int = 0) -> None:
        self._server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                access_log=False,
            )
        )
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self) -> ServerThread:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if not self._thread.is_alive():
                raise RuntimeError("server thread exited during startup")
            if time.monotonic() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.01)
        return self

    @property
    def port(self) -> int:
        sockets = self._server.servers[0].sockets
        return int(sockets[0].getsockname()[1])

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)
        if self._thread.is_alive():
            raise RuntimeError("server thread did not stop")


@dataclass
class RecordedRequest:
    body: dict[str, Any]
    headers: dict[str, str]


@dataclass
class Recorder:
    requests: list[RecordedRequest] = field(default_factory=list)


@dataclass
class MockUpstream:
    server: ServerThread
    recorder: Recorder

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.port}"

    def stop(self) -> None:
        self.server.stop()


def start_mock_upstream(response_body: dict[str, Any] | None = None) -> MockUpstream:
    recorder = Recorder()

    async def messages(request: Request) -> JSONResponse:
        body = await request.json()
        recorder.requests.append(
            RecordedRequest(body=body, headers=dict(request.headers))
        )
        return JSONResponse(response_body or MESSAGE)

    app = Starlette(routes=[Route("/v1/messages", messages, methods=["POST"])])
    return MockUpstream(server=ServerThread(app).start(), recorder=recorder)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def write_private(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o600)
    return path


def write_config(
    path: Path,
    *,
    port: int,
    anthropic_base_url: str,
    api_key: str,
    log_path: Path | None = None,
) -> Path:
    logging = 'level = "info"'
    if log_path is not None:
        logging += f'\npath = "{log_path}"'
    text = f"""
[server]
host = "127.0.0.1"
port = {port}

[providers.mock]
api_key = "{api_key}"
anthropic_base_url = "{anthropic_base_url}"

[routes.claude-sonnet-4-5]
provider = "mock"
model = "upstream-model"

[logging]
{logging}
"""
    return write_private(path, text)


@dataclass
class RouterHarness:
    upstream: MockUpstream
    server: ServerThread
    config: config.Config
    token: str
    api_key: str
    log_path: Path


@pytest.fixture
def router(tmp_path: Path) -> Iterator[RouterHarness]:
    api_key = "provider-" + secrets.token_urlsafe(16)
    upstream = start_mock_upstream()
    log_path = tmp_path / "logs" / "agent-router.log"
    config_path = write_config(
        tmp_path / "config.toml",
        port=free_port(),
        anthropic_base_url=upstream.base_url,
        api_key=api_key,
        log_path=log_path,
    )
    loaded = config.load(config_path)
    token = auth.generate_token()
    app = service.create_app(loaded, token, RequestLog(loaded.logging.path))
    server = ServerThread(app, port=loaded.port).start()
    try:
        yield RouterHarness(
            upstream=upstream,
            server=server,
            config=loaded,
            token=token,
            api_key=api_key,
            log_path=log_path,
        )
    finally:
        server.stop()
        upstream.stop()
