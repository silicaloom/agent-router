from __future__ import annotations

import asyncio
import json
import secrets
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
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

COUNT_TOKENS = {"input_tokens": 42}

OPENAI_MESSAGE = {
    "id": "chatcmpl-mock",
    "object": "chat.completion",
    "model": "provider-reported-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "hello from the mock"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11},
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
    path: str
    body: dict[str, Any]
    headers: dict[str, str]


@dataclass
class Recorder:
    requests: list[RecordedRequest] = field(default_factory=list)
    finished: threading.Event = field(default_factory=threading.Event)


@dataclass
class MockUpstream:
    server: ServerThread
    recorder: Recorder

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.port}"

    def stop(self) -> None:
        self.server.stop()


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _stream_events(recorder: Recorder, stream_delay: float) -> Any:
    yield _sse(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_stream",
                "type": "message",
                "role": "assistant",
                "model": "upstream-model",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 3, "output_tokens": 0},
            },
        },
    )
    yield _sse(
        "content_block_start",
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
    )
    yield _sse(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "hello "},
        },
    )
    await asyncio.sleep(stream_delay)
    yield _sse(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "world"},
        },
    )
    yield _sse(
        "content_block_stop",
        {"type": "content_block_stop", "index": 0},
    )
    yield _sse(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 2},
        },
    )
    yield _sse("message_stop", {"type": "message_stop"})
    recorder.finished.set()


def start_mock_upstream(
    response_body: dict[str, Any] | None = None,
    *,
    status: int = 200,
    delay: float = 0.0,
    stream_delay: float = 0.4,
    error_body: dict[str, Any] | None = None,
    error_content: str | None = None,
) -> MockUpstream:
    recorder = Recorder()

    async def messages(request: Request) -> Any:
        body = await request.json()
        recorder.requests.append(
            RecordedRequest(
                path=request.url.path, body=body, headers=dict(request.headers)
            )
        )
        if delay:
            await asyncio.sleep(delay)
        if status >= 400:
            if error_content is not None:
                return Response(
                    error_content, status_code=status, media_type="text/plain"
                )
            return JSONResponse(
                error_body
                or {"type": "error", "error": {"message": "upstream-error-body"}},
                status_code=status,
            )
        if body.get("stream"):
            return StreamingResponse(
                _stream_events(recorder, stream_delay),
                media_type="text/event-stream",
            )
        return JSONResponse(response_body or MESSAGE)

    async def count_tokens(request: Request) -> JSONResponse:
        body = await request.json()
        recorder.requests.append(
            RecordedRequest(
                path=request.url.path, body=body, headers=dict(request.headers)
            )
        )
        return JSONResponse(COUNT_TOKENS)

    app = Starlette(
        routes=[
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/v1/messages/count_tokens", count_tokens, methods=["POST"]),
        ]
    )
    return MockUpstream(server=ServerThread(app).start(), recorder=recorder)


def _openai_sse(data: dict[str, Any] | str) -> str:
    payload = data if isinstance(data, str) else json.dumps(data)
    return f"data: {payload}\n\n"


async def _openai_stream_events(
    recorder: Recorder, stream_delay: float, include_usage: bool
) -> Any:
    def chunk(
        delta: dict[str, Any], finish_reason: str | None = None
    ) -> dict[str, Any]:
        return {
            "id": "chatcmpl-stream",
            "object": "chat.completion.chunk",
            "model": "provider-reported-model",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }

    yield _openai_sse(chunk({"role": "assistant", "content": ""}))
    yield _openai_sse(chunk({"content": "hello "}))
    await asyncio.sleep(stream_delay)
    yield _openai_sse(chunk({"content": "world"}))
    yield _openai_sse(chunk({}, "stop"))
    if include_usage:
        yield _openai_sse(
            {
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "choices": [],
                "usage": {
                    "prompt_tokens": 7,
                    "completion_tokens": 4,
                    "total_tokens": 11,
                },
            }
        )
    yield _openai_sse("[DONE]")
    recorder.finished.set()


def start_mock_openai_upstream(
    response_body: dict[str, Any]
    | Callable[[dict[str, Any]], dict[str, Any]]
    | None = None,
    *,
    status: int = 200,
    delay: float = 0.0,
    stream_delay: float = 0.4,
    include_usage: bool = True,
    error_body: dict[str, Any] | None = None,
    error_content: str | None = None,
) -> MockUpstream:
    recorder = Recorder()

    async def chat_completions(request: Request) -> Any:
        body = await request.json()
        recorder.requests.append(
            RecordedRequest(
                path=request.url.path, body=body, headers=dict(request.headers)
            )
        )
        if delay:
            await asyncio.sleep(delay)
        if status >= 400:
            if error_content is not None:
                return Response(
                    error_content, status_code=status, media_type="text/plain"
                )
            return JSONResponse(
                error_body or {"error": {"message": "upstream-error-body"}},
                status_code=status,
            )
        if body.get("stream"):
            return StreamingResponse(
                _openai_stream_events(recorder, stream_delay, include_usage),
                media_type="text/event-stream",
            )
        if callable(response_body):
            return JSONResponse(response_body(body))
        return JSONResponse(response_body or OPENAI_MESSAGE)

    app = Starlette(
        routes=[
            Route("/v1/chat/completions", chat_completions, methods=["POST"]),
        ]
    )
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
    api_key: str,
    anthropic_base_url: str | None = None,
    openai_base_url: str | None = None,
    log_path: Path | None = None,
    models: dict[str, str] | None = None,
    timeout_seconds: float | None = None,
    max_body_bytes: int | None = None,
) -> Path:
    logging = 'level = "info"'
    if log_path is not None:
        logging += f'\npath = "{log_path}"'
    server = f"""
[server]
host = "127.0.0.1"
port = {port}
"""
    if timeout_seconds is not None:
        server += f"timeout_seconds = {timeout_seconds}\n"
    if max_body_bytes is not None:
        server += f"max_body_bytes = {max_body_bytes}\n"

    provider = f'[providers.mock]\napi_key = "{api_key}"\n'
    if anthropic_base_url is not None:
        provider += f'anthropic_base_url = "{anthropic_base_url}"\n'
    if openai_base_url is not None:
        provider += f'openai_base_url = "{openai_base_url}"\n'

    provider += "\n[providers.mock.models]\n"
    for pattern, model in (models or {"claude-sonnet-4-5": "upstream-model"}).items():
        provider += f'"{pattern}" = "{model}"\n'

    text = f"""{server}
{provider}
[logging]
{logging}
"""
    written = write_private(path, text)
    write_private(path.parent / "active", "mock\n")
    return written


@dataclass
class RouterHarness:
    upstream: MockUpstream | None
    server: ServerThread
    config: config.Config
    token: str
    api_key: str
    log_path: Path


def _stop(harness: RouterHarness) -> None:
    harness.server.stop()
    if harness.upstream is not None:
        harness.upstream.stop()


@pytest.fixture
def router_factory(tmp_path: Path) -> Iterator[Callable[..., RouterHarness]]:
    started: list[RouterHarness] = []

    def make(
        *,
        upstream: MockUpstream | None = None,
        anthropic_base_url: str | None = None,
        openai_base_url: str | None = None,
        models: dict[str, str] | None = None,
        timeout_seconds: float | None = None,
        max_body_bytes: int | None = None,
    ) -> RouterHarness:
        api_key = "provider-" + secrets.token_urlsafe(16)
        if anthropic_base_url is None and openai_base_url is None:
            if upstream is None:
                upstream = start_mock_upstream()
            anthropic_base_url = upstream.base_url
        index = len(started)
        log_path = tmp_path / "logs" / f"agent-router-{index}.log"
        # Each router gets its own directory: the active file sits beside its
        # config, so two routers in one test must not share one.
        config_path = write_config(
            tmp_path / f"router-{index}" / "config.toml",
            port=free_port(),
            anthropic_base_url=anthropic_base_url,
            openai_base_url=openai_base_url,
            api_key=api_key,
            log_path=log_path,
            models=models,
            timeout_seconds=timeout_seconds,
            max_body_bytes=max_body_bytes,
        )
        loaded = config.load(config_path)
        token = auth.generate_token()
        app = service.create_app(loaded, token, RequestLog(loaded.logging.path))
        server = ServerThread(app, port=loaded.port).start()
        harness = RouterHarness(
            upstream=upstream,
            server=server,
            config=loaded,
            token=token,
            api_key=api_key,
            log_path=log_path,
        )
        started.append(harness)
        return harness

    try:
        yield make
    finally:
        for harness in started:
            _stop(harness)


@pytest.fixture
def router(router_factory: Callable[..., RouterHarness]) -> RouterHarness:
    return router_factory()
