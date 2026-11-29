from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from agent_router import config
from agent_router.adapters import CanonicalRequest, UpstreamResult, UpstreamStream
from agent_router.errors import UpstreamError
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


def provider(base: str = "https://upstream.example.com/v1") -> config.Provider:
    return config.Provider(
        name="first",
        api_key="provider-key",
        base_urls={"openai": base},
        models={"claude-*": "upstream-model"},
    )


CHAT_COMPLETIONS_URL = "https://upstream.example.com/v1/chat/completions"


def request(stream: bool = False) -> CanonicalRequest:
    return CanonicalRequest(
        original={**BODY, "stream": stream},
        model="claude-sonnet-4-5",
        stream=stream,
    ).with_upstream_model("upstream-model")


STREAM_BYTES = (
    b'data: {"choices":[{"index":0,"delta":{"content":"hello "},'
    b'"finish_reason":null}]}\n\n'
    b'data: {"choices":[{"index":0,"delta":{"content":"world"},'
    b'"finish_reason":null}]}\n\n'
    b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
    b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":2}}\n\n'
    b"data: [DONE]\n\n"
)


async def test_a_streaming_request_returns_translated_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(sent: httpx.Request) -> httpx.Response:
        seen.append(sent)
        return httpx.Response(200, content=STREAM_BYTES)

    install_transport(monkeypatch, handler)

    result = await OpenAIUpstream().send(request(stream=True), provider(), 10.0)

    assert isinstance(result, UpstreamStream)
    assert result.status == 200
    events = [event async for event in result.events]
    assert [event.event for event in events] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    assert result.usage.input_tokens == 7
    assert result.usage.output_tokens == 2
    assert result.usage.estimated is False

    payload = json.loads(seen[0].content)
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["n"] == 1


async def test_a_base_url_without_v1_gets_one_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(sent: httpx.Request) -> httpx.Response:
        seen.append(sent)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hi"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    install_transport(monkeypatch, handler)

    await OpenAIUpstream().send(
        request(), provider("https://upstream.example.com"), 10.0
    )

    assert str(seen[0].url) == CHAT_COMPLETIONS_URL


async def test_a_base_url_with_a_versioned_path_appends_only_the_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(sent: httpx.Request) -> httpx.Response:
        seen.append(sent)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hi"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    install_transport(monkeypatch, handler)

    await OpenAIUpstream().send(
        request(), provider("https://upstream.example.com/api/plan/v3"), 10.0
    )

    assert (
        str(seen[0].url) == "https://upstream.example.com/api/plan/v3/chat/completions"
    )


async def test_a_streaming_non_success_status_is_returned_for_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch,
        lambda sent: httpx.Response(429, json={"error": {"message": "slow down"}}),
    )

    result = await OpenAIUpstream().send(request(stream=True), provider(), 10.0)

    assert isinstance(result, UpstreamResult)
    assert result.status == 429
    assert result.body == {"error": {"message": "slow down"}}
    assert result.error_message == "slow down"


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (httpx.ReadTimeout("too slow"), 504),
        (httpx.ConnectError("refused"), 502),
    ],
)
async def test_streaming_transport_failures_are_mapped(
    monkeypatch: pytest.MonkeyPatch,
    failure: httpx.HTTPError,
    status: int,
) -> None:
    def handler(sent: httpx.Request) -> httpx.Response:
        raise failure

    install_transport(monkeypatch, handler)

    with pytest.raises(UpstreamError) as error:
        await OpenAIUpstream().send(request(stream=True), provider(), 10.0)

    assert error.value.status == status
    assert "first" in error.value.message
    assert CHAT_COMPLETIONS_URL in error.value.message


class RecordingByteStream(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self) -> Any:
        yield (
            b'data: {"choices":[{"index":0,"delta":{"content":"hi"},'
            b'"finish_reason":null}]}\n\n'
        )
        yield b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        yield b"data: [DONE]\n\n"

    async def aclose(self) -> None:
        self.closed = True


async def test_abandoning_the_stream_closes_the_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = RecordingByteStream()
    install_transport(monkeypatch, lambda sent: httpx.Response(200, stream=stream))

    result = await OpenAIUpstream().send(request(stream=True), provider(), 10.0)

    assert isinstance(result, UpstreamStream)
    assert await anext(result.events) is not None
    await result.events.aclose()

    assert stream.closed is True


async def test_an_invalid_stream_event_is_a_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch, lambda sent: httpx.Response(200, content=b"data: not json\n\n")
    )

    result = await OpenAIUpstream().send(request(stream=True), provider(), 10.0)

    assert isinstance(result, UpstreamStream)
    with pytest.raises(UpstreamError) as error:
        [event async for event in result.events]

    assert error.value.status == 502
    assert "first" in error.value.message
    assert CHAT_COMPLETIONS_URL in error.value.message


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
    assert result.error_message == "slow down"


async def test_invalid_json_is_a_502(monkeypatch: pytest.MonkeyPatch) -> None:
    install_transport(
        monkeypatch, lambda sent: httpx.Response(200, content=b"not json")
    )

    with pytest.raises(UpstreamError) as error:
        await OpenAIUpstream().send(request(), provider(), 10.0)

    assert error.value.status == 502
    assert "first" in error.value.message
    assert CHAT_COMPLETIONS_URL in error.value.message


async def test_a_timeout_is_a_504(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(sent: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("too slow")

    install_transport(monkeypatch, handler)

    with pytest.raises(UpstreamError) as error:
        await OpenAIUpstream().send(request(), provider(), 0.1)

    assert error.value.status == 504
    assert "first" in error.value.message
    assert CHAT_COMPLETIONS_URL in error.value.message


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
    assert CHAT_COMPLETIONS_URL in error.value.message
