from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from agent_router import config
from agent_router.adapters import CanonicalRequest
from agent_router.errors import UpstreamError
from agent_router.upstream.anthropic import AnthropicUpstream

MESSAGE = {"id": "msg_1", "type": "message", "content": []}
BODY = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 16,
    "system": [{"type": "text", "text": "keep me"}],
    "messages": [{"role": "user", "content": "hello"}],
}


def install_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    original = httpx.AsyncClient

    def factory(*args: object, **kwargs: object) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(handler)
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("agent_router.upstream.anthropic.httpx.AsyncClient", factory)


def provider(base: str = "https://upstream.example.com") -> config.Provider:
    return config.Provider(
        name="first",
        api_key="provider-key",
        anthropic_base_url=base,
    )


async def test_send_forwards_the_request_with_the_provider_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=MESSAGE)

    install_transport(monkeypatch, handler)
    request = CanonicalRequest(
        original=BODY,
        model="claude-sonnet-4-5",
        headers={
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "tools-2024-04-04",
        },
    )
    request = request.with_upstream_model("upstream-model")

    result = await AnthropicUpstream().send(request, provider(), 10.0)

    assert result.status == 200
    assert result.body == MESSAGE
    forwarded = seen[0]
    assert str(forwarded.url) == "https://upstream.example.com/v1/messages"
    assert forwarded.headers["x-api-key"] == "provider-key"
    assert forwarded.headers["anthropic-version"] == "2023-06-01"
    assert forwarded.headers["anthropic-beta"] == "tools-2024-04-04"
    assert "authorization" not in forwarded.headers
    assert "cookie" not in forwarded.headers
    payload = json.loads(forwarded.content)
    assert payload["model"] == "upstream-model"
    assert payload["system"] == BODY["system"]
    assert payload["messages"] == BODY["messages"]


async def test_a_v1_base_url_does_not_duplicate_the_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=MESSAGE)

    install_transport(monkeypatch, handler)
    request = CanonicalRequest(original=BODY, model="claude-sonnet-4-5")

    await AnthropicUpstream().send(
        request, provider("https://upstream.example.com/v1"), 10.0
    )

    assert str(seen[0].url) == "https://upstream.example.com/v1/messages"


async def test_a_non_success_status_is_returned_for_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(429, json={"error": "slow down"}),
    )

    result = await AnthropicUpstream().send(
        CanonicalRequest(original=BODY, model="claude-sonnet-4-5"),
        provider(),
        10.0,
    )

    assert result.status == 429
    assert result.body == {"error": "slow down"}


async def test_a_non_json_error_body_becomes_an_empty_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(500, content=b"not json"),
    )

    result = await AnthropicUpstream().send(
        CanonicalRequest(original=BODY, model="claude-sonnet-4-5"),
        provider(),
        10.0,
    )

    assert result.status == 500
    assert result.body == {}


async def test_a_timeout_is_a_504(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow")

    install_transport(monkeypatch, handler)

    with pytest.raises(UpstreamError) as error:
        await AnthropicUpstream().send(
            CanonicalRequest(original=BODY, model="claude-sonnet-4-5"),
            provider(),
            0.1,
        )

    assert error.value.status == 504
    assert "first" in error.value.message


async def test_a_connection_failure_is_a_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    install_transport(monkeypatch, handler)

    with pytest.raises(UpstreamError) as error:
        await AnthropicUpstream().send(
            CanonicalRequest(original=BODY, model="claude-sonnet-4-5"),
            provider(),
            10.0,
        )

    assert error.value.status == 502
    assert "first" in error.value.message


async def test_invalid_json_is_a_502(monkeypatch: pytest.MonkeyPatch) -> None:
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(200, content=b"not json"),
    )

    with pytest.raises(UpstreamError) as error:
        await AnthropicUpstream().send(
            CanonicalRequest(original=BODY, model="claude-sonnet-4-5"),
            provider(),
            10.0,
        )

    assert error.value.status == 502


async def test_a_non_object_json_body_is_a_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(200, json=[1, 2]),
    )

    with pytest.raises(UpstreamError) as error:
        await AnthropicUpstream().send(
            CanonicalRequest(original=BODY, model="claude-sonnet-4-5"),
            provider(),
            10.0,
        )

    assert error.value.status == 502
