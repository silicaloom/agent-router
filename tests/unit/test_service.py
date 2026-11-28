from __future__ import annotations

import json
from dataclasses import dataclass, replace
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


@dataclass
class Harness:
    app: service.App
    logger: RequestLog
    fake: FakeUpstream
    token: str
    config: config.Config
    log_path: Path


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


def make_app(tmp_path: Path, result: UpstreamResult | None = None) -> Harness:
    loaded = make_config(tmp_path)
    token = auth.generate_token()
    logger = RequestLog(loaded.logging.path)
    app = service.create_app(loaded, token, logger)
    fake = FakeUpstream(result or UpstreamResult(status=200, body=MESSAGE))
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
    assert timeout == service.UPSTREAM_TIMEOUT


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
        result=UpstreamResult(status=429, body={"error": "slow down"}),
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
