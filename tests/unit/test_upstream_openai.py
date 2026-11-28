from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from agent_router import config
from agent_router.adapters import CanonicalRequest
from agent_router.errors import RequestValidationError, UpstreamError
from agent_router.upstream.openai import OpenAIUpstream

BODY = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 16,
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

    monkeypatch.setattr("agent_router.upstream.openai.httpx.AsyncClient", factory)


def provider() -> config.Provider:
    return config.Provider(
        name="first",
        api_key="provider-key",
        openai_base_url="https://upstream.example.com/v1",
    )


def request(stream: bool = False) -> CanonicalRequest:
    return CanonicalRequest(
        original={**BODY, "stream": stream},
        model="claude-sonnet-4-5",
        stream=stream,
    ).with_upstream_model("upstream-model")


async def test_a_streaming_request_is_rejected_before_a_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []
    install_transport(
        monkeypatch, lambda sent: seen.append(sent) or httpx.Response(200)
    )

    with pytest.raises(RequestValidationError):
        await OpenAIUpstream().send(request(stream=True), provider(), 10.0)

    assert seen == []


async def test_a_non_success_status_is_returned_for_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch,
        lambda sent: httpx.Response(429, json={"error": {"message": "slow down"}}),
    )

    result = await OpenAIUpstream().send(request(), provider(), 10.0)

    assert result.status == 429
    assert result.body == {"error": {"message": "slow down"}}


async def test_invalid_json_is_a_502(monkeypatch: pytest.MonkeyPatch) -> None:
    install_transport(
        monkeypatch, lambda sent: httpx.Response(200, content=b"not json")
    )

    with pytest.raises(UpstreamError) as error:
        await OpenAIUpstream().send(request(), provider(), 10.0)

    assert error.value.status == 502
    assert "first" in error.value.message
    assert provider().openai_chat_completions_url() in error.value.message


async def test_a_timeout_is_a_504(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(sent: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow")

    install_transport(monkeypatch, handler)

    with pytest.raises(UpstreamError) as error:
        await OpenAIUpstream().send(request(), provider(), 0.1)

    assert error.value.status == 504
    assert "first" in error.value.message
    assert provider().openai_chat_completions_url() in error.value.message


async def test_a_connection_failure_is_a_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(sent: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    install_transport(monkeypatch, handler)

    with pytest.raises(UpstreamError) as error:
        await OpenAIUpstream().send(request(), provider(), 10.0)

    assert error.value.status == 502
    assert "first" in error.value.message
    assert provider().openai_chat_completions_url() in error.value.message
