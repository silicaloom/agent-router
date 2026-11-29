from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_router import adapters, auth, config, service
from agent_router.adapters import (
    CanonicalRequest,
    SseEvent,
    UpstreamResult,
    UpstreamStream,
    Usage,
)
from agent_router.logging import RequestLog

MESSAGE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "upstream-model",
    "content": [{"type": "text", "text": "hello"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 3, "output_tokens": 2},
}

REQUEST_BODY = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 16,
    "messages": [{"role": "user", "content": "hello"}],
}


class FakeUpstream:
    def __init__(
        self,
        result: UpstreamResult | UpstreamStream,
        count_result: UpstreamResult | None = None,
    ) -> None:
        self.result = result
        self.count_result = count_result or UpstreamResult(
            status=200, body={"input_tokens": 7}, usage=Usage(input_tokens=7)
        )
        self.calls: list[tuple[CanonicalRequest, config.Provider, float]] = []
        self.count_calls: list[tuple[CanonicalRequest, config.Provider, float]] = []

    async def send(
        self,
        request: CanonicalRequest,
        provider: config.Provider,
        timeout: float,
    ) -> UpstreamResult | UpstreamStream:
        self.calls.append((request, provider, timeout))
        return self.result

    async def count_tokens(
        self,
        request: CanonicalRequest,
        provider: config.Provider,
        timeout: float,
    ) -> UpstreamResult:
        self.count_calls.append((request, provider, timeout))
        return self.count_result


class DummyUpstream:
    """A test-only adapter registered under a protocol name the service looks up."""

    def __init__(self) -> None:
        self.calls: list[CanonicalRequest] = []

    async def send(
        self,
        request: CanonicalRequest,
        provider: config.Provider,
        timeout: float,
    ) -> UpstreamResult:
        self.calls.append(request)
        return UpstreamResult(
            status=200,
            body=MESSAGE,
            usage=Usage(input_tokens=3, output_tokens=2),
        )

    async def count_tokens(
        self,
        request: CanonicalRequest,
        provider: config.Provider,
        timeout: float,
    ) -> UpstreamResult:
        return UpstreamResult(
            status=200, body={"input_tokens": 5}, usage=Usage(input_tokens=5)
        )


class DummyIngress:
    """A test-only ingress adapter that replaces one registered by name."""

    def __init__(self) -> None:
        self.parsed: list[CanonicalRequest] = []

    def parse(
        self, body: dict[str, Any], headers: Mapping[str, str]
    ) -> CanonicalRequest:
        canonical = CanonicalRequest(original=body, model=body["model"])
        self.parsed.append(canonical)
        return canonical

    def encode_message(self, message: dict[str, Any]) -> dict[str, Any]:
        return {"encoded_by": "dummy"}

    def encode_count_tokens(self, body: dict[str, Any]) -> dict[str, Any]:
        return body

    def encode_stream(self, event: SseEvent) -> bytes:
        return b""


@dataclass
class Harness:
    app: service.App
    logger: RequestLog
    fake: FakeUpstream
    token: str
    config: config.Config
    log_path: Path


def make_config(
    tmp_path: Path,
    *,
    timeout_seconds: float = 120.0,
    max_body_bytes: int = 32 * 1024 * 1024,
    protocols: dict[str, str] | None = None,
    models: dict[str, str] | None = None,
) -> config.Config:
    provider = config.Provider(
        name="first",
        api_key="provider-key",
        base_urls=protocols or {"anthropic": "https://upstream.example.com"},
        models=models or {"claude-sonnet-4-5": "upstream-model"},
    )
    return config.Config(
        path=tmp_path / "config.toml",
        host="127.0.0.1",
        port=8787,
        providers={"first": provider},
        logging=config.LoggingConfig(
            level="info", path=tmp_path / "logs" / "agent-router.log"
        ),
        timeout_seconds=timeout_seconds,
        max_body_bytes=max_body_bytes,
    )


def _write_active(loaded: config.Config, name: str) -> None:
    path = loaded.path.parent / "active"
    path.write_text(f"{name}\n")
    path.chmod(0o600)


def make_app(
    tmp_path: Path,
    result: UpstreamResult | UpstreamStream | None = None,
    *,
    count_result: UpstreamResult | None = None,
    timeout_seconds: float = 120.0,
    max_body_bytes: int = 32 * 1024 * 1024,
) -> Harness:
    loaded = make_config(
        tmp_path, timeout_seconds=timeout_seconds, max_body_bytes=max_body_bytes
    )
    _write_active(loaded, "first")
    token = auth.generate_token()
    logger = RequestLog(loaded.logging.path)
    app = service.create_app(loaded, token, logger)
    fake = FakeUpstream(
        result or UpstreamResult(status=200, body=MESSAGE),
        count_result=count_result,
    )
    adapters.register_upstream("anthropic", fake)  # type: ignore[arg-type]
    return Harness(
        app=app,
        logger=logger,
        fake=fake,
        token=token,
        config=loaded,
        log_path=loaded.logging.path,
    )


async def call(
    app: service.App,
    method: str,
    path: str,
    *,
    token: str | None = None,
    header: str = "authorization",
    json_body: Any = None,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    request_headers = dict(headers or {})
    if token is not None:
        request_headers[header] = (
            f"Bearer {token}" if header == "authorization" else token
        )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        return await client.request(
            method,
            path,
            headers=request_headers,
            json=json_body,
            content=content,
        )


def log_records(harness: Harness) -> list[dict[str, Any]]:
    return [json.loads(line) for line in harness.log_path.read_text().splitlines()]


async def test_health_is_public_and_reports_no_secret(tmp_path: Path) -> None:
    harness = make_app(tmp_path)

    response = await call(harness.app, "GET", "/health")

    assert response.status_code == 200
    body = response.json()
    assert body["version"]
    assert body["listener"] == "http://127.0.0.1:8787"
    assert body["providers"] == ["first"]
    assert body["active"] == "first"
    assert harness.token not in response.text
    assert "provider-key" not in response.text


async def test_health_is_logged(tmp_path: Path) -> None:
    harness = make_app(tmp_path)

    await call(harness.app, "GET", "/health")

    [record] = log_records(harness)
    assert record["status"] == 200
    assert record["model"] is None
    assert record["provider"] is None
    assert record["protocol"] is None
    assert "request_id" in record
    assert "duration_ms" in record


async def test_requests_without_a_token_are_rejected(tmp_path: Path) -> None:
    harness = make_app(tmp_path)

    response = await call(harness.app, "POST", "/v1/messages", json_body=REQUEST_BODY)

    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"
    assert not harness.fake.calls


@pytest.mark.parametrize("header", ["authorization", "x-api-key"])
async def test_a_wrong_token_is_rejected(tmp_path: Path, header: str) -> None:
    harness = make_app(tmp_path)

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token="wrong-token",
        header=header,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 401
    assert not harness.fake.calls


@pytest.mark.parametrize("header", ["authorization", "x-api-key"])
async def test_either_token_header_is_accepted(tmp_path: Path, header: str) -> None:
    harness = make_app(tmp_path)

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        header=header,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert len(harness.fake.calls) == 1


async def test_a_message_request_uses_the_route_upstream_model(
    tmp_path: Path,
) -> None:
    harness = make_app(tmp_path)

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert response.json() == MESSAGE
    request, provider, timeout = harness.fake.calls[0]
    assert request.model == "claude-sonnet-4-5"
    assert request.upstream_model == "upstream-model"
    assert request.original == REQUEST_BODY
    assert provider.name == "first"
    assert timeout == harness.config.timeout_seconds


async def test_a_route_miss_is_a_400_listing_patterns(tmp_path: Path) -> None:
    harness = make_app(tmp_path)

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body={**REQUEST_BODY, "model": "unknown-model"},
    )

    assert response.status_code == 400
    assert "claude-sonnet-4-5" in response.json()["error"]["message"]
    assert not harness.fake.calls


async def test_invalid_json_is_a_400(tmp_path: Path) -> None:
    harness = make_app(tmp_path)

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        content=b"{not json",
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert not harness.fake.calls


async def test_unknown_path_is_a_404_in_the_anthropic_envelope(
    tmp_path: Path,
) -> None:
    harness = make_app(tmp_path)

    response = await call(harness.app, "GET", "/v1/unknown", token=harness.token)

    assert response.status_code == 404
    assert response.json()["type"] == "error"
    assert log_records(harness)[0]["status"] == 404


async def test_wrong_method_is_a_405_in_the_anthropic_envelope(
    tmp_path: Path,
) -> None:
    harness = make_app(tmp_path)

    response = await call(harness.app, "GET", "/v1/messages", token=harness.token)

    assert response.status_code == 405
    assert response.json()["type"] == "error"
    assert log_records(harness)[0]["status"] == 405


async def test_upstream_errors_keep_the_status_and_map_the_type(
    tmp_path: Path,
) -> None:
    harness = make_app(
        tmp_path,
        result=UpstreamResult(
            status=429,
            body={},
            error_message="quota exceeded for this account",
        ),
    )

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 429
    assert response.json()["error"]["type"] == "rate_limit_error"
    message = response.json()["error"]["message"]
    assert "first" in message
    assert "429" in message
    assert "quota exceeded for this account" in message
    [record] = log_records(harness)
    assert record["error"] == "rate_limit_error"
    assert record["upstream_message"] == "quota exceeded for this account"


async def test_requests_and_errors_are_logged_without_secrets(tmp_path: Path) -> None:
    harness = make_app(tmp_path)

    await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body=REQUEST_BODY,
    )
    await call(
        harness.app,
        "POST",
        "/v1/messages",
        token="wrong-token",
        json_body=REQUEST_BODY,
    )

    records = log_records(harness)
    assert len(records) == 2
    assert {record["status"] for record in records} == {200, 401}
    assert records[0]["provider"] == "first"
    assert records[0]["protocol"] == "anthropic"
    assert records[0]["model"] == "claude-sonnet-4-5"
    assert "duration_ms" in records[0]
    assert "request_id" in records[0]
    contents = harness.log_path.read_text()
    assert harness.token not in contents
    assert "provider-key" not in contents


def test_listener_url_brackets_ipv6(tmp_path: Path) -> None:
    loaded = replace(make_config(tmp_path), host="::1")

    assert service.listener_url(loaded) == "http://[::1]:8787"


async def test_the_configured_timeout_is_passed_to_the_upstream(tmp_path: Path) -> None:
    harness = make_app(tmp_path, timeout_seconds=5.5)

    await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body=REQUEST_BODY,
    )

    assert harness.fake.calls[0][2] == 5.5


async def stream_events() -> AsyncIterator[SseEvent]:
    yield SseEvent(
        event="message_start",
        data={"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
    )
    yield SseEvent(
        event="content_block_delta",
        data={
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "hello"},
        },
    )
    yield SseEvent(
        event="message_delta",
        data={"type": "message_delta", "usage": {"output_tokens": 2}},
    )
    yield SseEvent(event="message_stop", data={"type": "message_stop"})


async def test_a_streaming_response_is_encoded_as_sse_and_logged(
    tmp_path: Path,
) -> None:
    harness = make_app(
        tmp_path,
        result=UpstreamStream(
            status=200,
            events=stream_events(),
            usage=Usage(input_tokens=3, output_tokens=2),
        ),
    )

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body={**REQUEST_BODY, "stream": True},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    text = response.text
    assert text.startswith("event: message_start\ndata: ")
    assert text.endswith('event: message_stop\ndata: {"type":"message_stop"}\n\n')

    [record] = log_records(harness)
    assert record["status"] == 200
    assert record["stream"] is True
    assert record["input_tokens"] == 3
    assert record["output_tokens"] == 2


async def test_count_tokens_forwards_and_returns_input_tokens(tmp_path: Path) -> None:
    harness = make_app(
        tmp_path,
        count_result=UpstreamResult(
            status=200, body={"input_tokens": 42}, usage=Usage(input_tokens=42)
        ),
    )

    response = await call(
        harness.app,
        "POST",
        "/v1/messages/count_tokens",
        token=harness.token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert response.json() == {"input_tokens": 42}
    request, provider, timeout = harness.fake.count_calls[0]
    assert request.upstream_model == "upstream-model"
    assert provider.name == "first"
    assert timeout == harness.config.timeout_seconds
    [record] = log_records(harness)
    assert record["input_tokens"] == 42
    assert record["status"] == 200


async def test_a_declared_body_over_the_limit_is_a_413(tmp_path: Path) -> None:
    content = json.dumps(REQUEST_BODY).encode()
    harness = make_app(tmp_path, max_body_bytes=len(content) - 1)

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        content=content,
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 413
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert not harness.fake.calls
    [record] = log_records(harness)
    assert record["status"] == 413
    assert record["error"] == "invalid_request_error"


async def test_a_streamed_body_over_the_limit_is_a_413(tmp_path: Path) -> None:
    harness = make_app(tmp_path, max_body_bytes=16)
    payload = json.dumps(REQUEST_BODY).encode()

    async def chunks() -> AsyncIterator[bytes]:
        for offset in range(0, len(payload), 8):
            yield payload[offset : offset + 8]

    transport = httpx.ASGITransport(app=harness.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        response = await client.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {harness.token}"},
            content=chunks(),
        )

    assert response.status_code == 413
    assert not harness.fake.calls


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (401, "authentication_error"),
        (403, "permission_error"),
        (404, "not_found_error"),
        (429, "rate_limit_error"),
        (500, "api_error"),
        (503, "api_error"),
    ],
)
async def test_upstream_status_maps_to_the_same_status_and_type(
    tmp_path: Path, status: int, error_type: str
) -> None:
    harness = make_app(
        tmp_path, result=UpstreamResult(status=status, body={"error": "declined"})
    )

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == status
    assert response.json()["error"]["type"] == error_type
    assert response.json()["error"]["message"] == (
        f"upstream provider first returned status {status}"
    )
    [record] = log_records(harness)
    assert record["status"] == status
    assert record["error"] == error_type
    assert record["upstream_message"] is None


async def test_an_upstream_adapter_registered_by_name_is_used(
    tmp_path: Path,
) -> None:
    dummy = DummyUpstream()
    adapters.register_upstream("dummy", dummy)  # type: ignore[arg-type]
    loaded = make_config(tmp_path, protocols={"dummy": "https://dummy.example.com"})
    _write_active(loaded, "first")
    token = auth.generate_token()
    logger = RequestLog(loaded.logging.path)
    app = service.create_app(loaded, token, logger)

    response = await call(
        app,
        "POST",
        "/v1/messages",
        token=token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert response.json() == MESSAGE
    assert len(dummy.calls) == 1
    records = [
        json.loads(line) for line in loaded.logging.path.read_text().splitlines()
    ]
    [record] = records
    assert record["protocol"] == "dummy"
    assert record["provider"] == "first"
    assert record["status"] == 200


async def test_an_ingress_adapter_can_be_replaced_by_name(tmp_path: Path) -> None:
    harness = make_app(tmp_path)
    dummy = DummyIngress()
    adapters.register_ingress("anthropic", dummy)  # type: ignore[arg-type]

    response = await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert response.json() == {"encoded_by": "dummy"}
    assert len(dummy.parsed) == 1
    [record] = log_records(harness)
    assert record["status"] == 200
    assert record["protocol"] == "anthropic"


async def test_a_non_streaming_response_logs_usage(tmp_path: Path) -> None:
    harness = make_app(
        tmp_path,
        result=UpstreamResult(
            status=200, body=MESSAGE, usage=Usage(input_tokens=3, output_tokens=2)
        ),
    )

    await call(
        harness.app,
        "POST",
        "/v1/messages",
        token=harness.token,
        json_body=REQUEST_BODY,
    )

    [record] = log_records(harness)
    assert record["input_tokens"] == 3
    assert record["output_tokens"] == 2
    assert record["usage_estimated"] is False
    assert record["upstream_model"] == "upstream-model"
    assert record["route"] == "claude-sonnet-4-5"
    assert record["stream"] is False
