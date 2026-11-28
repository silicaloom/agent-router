from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_router import adapters, auth, config, service
from agent_router.adapters import CanonicalRequest, UpstreamResult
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
    def __init__(self, result: UpstreamResult) -> None:
        self.result = result
        self.calls: list[tuple[CanonicalRequest, config.Provider, float]] = []

    async def send(
        self,
        request: CanonicalRequest,
        provider: config.Provider,
        timeout: float,
    ) -> UpstreamResult:
        self.calls.append((request, provider, timeout))
        return self.result


def make_config(tmp_path: Path) -> config.Config:
    provider = config.Provider(
        name="first",
        api_key="provider-key",
        anthropic_base_url="https://upstream.example.com",
    )
    return config.Config(
        path=tmp_path / "config.toml",
        host="127.0.0.1",
        port=8787,
        providers={"first": provider},
        routes={
            "claude-sonnet-4-5": config.Route(
                pattern="claude-sonnet-4-5",
                provider="first",
                model="upstream-model",
            )
        },
        logging=config.LoggingConfig(
            level="info", path=tmp_path / "logs" / "agent-router.log"
        ),
    )


def make_app(
    tmp_path: Path, result: UpstreamResult | None = None
) -> tuple[service.App, RequestLog, FakeUpstream]:
    loaded = make_config(tmp_path)
    token = auth.generate_token()
    log = RequestLog(loaded.logging.path)
    app = service.create_app(loaded, token, log)
    fake = FakeUpstream(result or UpstreamResult(status=200, body=MESSAGE))
    adapters.register_upstream("anthropic", fake)  # type: ignore[arg-type]
    return app, log, fake


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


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


async def test_health_is_public_and_reports_no_secret(tmp_path: Path) -> None:
    app, _, _ = make_app(tmp_path)
    token = app.state.token

    response = await call(app, "GET", "/health")

    assert response.status_code == 200
    body = response.json()
    assert body["version"]
    assert body["listener"] == "http://127.0.0.1:8787"
    assert body["providers"] == ["first"]
    assert token not in response.text
    assert "provider-key" not in response.text


async def test_requests_without_a_token_are_rejected(tmp_path: Path) -> None:
    app, _, fake = make_app(tmp_path)

    response = await call(app, "POST", "/v1/messages", json_body=REQUEST_BODY)

    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"
    assert not fake.calls


@pytest.mark.parametrize("header", ["authorization", "x-api-key"])
async def test_a_wrong_token_is_rejected(tmp_path: Path, header: str) -> None:
    app, _, fake = make_app(tmp_path)

    response = await call(
        app,
        "POST",
        "/v1/messages",
        token="wrong-token",
        header=header,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 401
    assert not fake.calls


@pytest.mark.parametrize("header", ["authorization", "x-api-key"])
async def test_either_token_header_is_accepted(tmp_path: Path, header: str) -> None:
    app, _, fake = make_app(tmp_path)

    response = await call(
        app,
        "POST",
        "/v1/messages",
        token=app.state.token,
        header=header,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert len(fake.calls) == 1


async def test_a_message_request_uses_the_route_upstream_model(tmp_path: Path) -> None:
    app, _, fake = make_app(tmp_path)

    response = await call(
        app,
        "POST",
        "/v1/messages",
        token=app.state.token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 200
    assert response.json() == MESSAGE
    request, provider, timeout = fake.calls[0]
    assert request.model == "claude-sonnet-4-5"
    assert request.upstream_model == "upstream-model"
    assert request.original == REQUEST_BODY
    assert provider.name == "first"
    assert timeout == service.UPSTREAM_TIMEOUT


async def test_a_route_miss_is_a_400_listing_patterns(tmp_path: Path) -> None:
    app, _, fake = make_app(tmp_path)

    response = await call(
        app,
        "POST",
        "/v1/messages",
        token=app.state.token,
        json_body={**REQUEST_BODY, "model": "unknown-model"},
    )

    assert response.status_code == 400
    assert "claude-sonnet-4-5" in response.json()["error"]["message"]
    assert not fake.calls


async def test_invalid_json_is_a_400(tmp_path: Path) -> None:
    app, _, fake = make_app(tmp_path)

    response = await call(
        app,
        "POST",
        "/v1/messages",
        token=app.state.token,
        content=b"{not json",
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert not fake.calls


async def test_unknown_path_is_a_404_in_the_anthropic_envelope(
    tmp_path: Path,
) -> None:
    app, _, _ = make_app(tmp_path)

    response = await call(app, "GET", "/v1/unknown", token=app.state.token)

    assert response.status_code == 404
    assert response.json()["type"] == "error"


async def test_wrong_method_is_a_405_in_the_anthropic_envelope(
    tmp_path: Path,
) -> None:
    app, _, _ = make_app(tmp_path)

    response = await call(app, "GET", "/v1/messages", token=app.state.token)

    assert response.status_code == 405
    assert response.json()["type"] == "error"


async def test_upstream_errors_keep_the_status_and_map_the_type(
    tmp_path: Path,
) -> None:
    app, _, _ = make_app(
        tmp_path,
        result=UpstreamResult(status=429, body={"error": "slow down"}),
    )

    response = await call(
        app,
        "POST",
        "/v1/messages",
        token=app.state.token,
        json_body=REQUEST_BODY,
    )

    assert response.status_code == 429
    assert response.json()["error"]["type"] == "rate_limit_error"


async def test_requests_and_errors_are_logged_without_secrets(tmp_path: Path) -> None:
    app, _, _ = make_app(tmp_path)

    await call(
        app,
        "POST",
        "/v1/messages",
        token=app.state.token,
        json_body=REQUEST_BODY,
    )
    await call(app, "POST", "/v1/messages", token="wrong-token", json_body=REQUEST_BODY)

    lines = app.state.config.logging.path.read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert len(records) == 2
    assert {record["status"] for record in records} == {200, 401}
    assert records[0]["provider"] == "first"
    assert records[0]["protocol"] == "anthropic"
    assert records[0]["model"] == "claude-sonnet-4-5"
    assert "duration_ms" in records[0]
    assert "request_id" in records[0]
    assert app.state.token not in app.state.config.logging.path.read_text()
    assert "provider-key" not in app.state.config.logging.path.read_text()
