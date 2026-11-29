from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from agent_router import config
from agent_router.adapters import (
    CanonicalRequest,
    SseEvent,
    UpstreamResult,
    UpstreamStream,
)
from agent_router.errors import UpstreamError
from agent_router.upstream.anthropic import AnthropicUpstream

MESSAGE = {"id": "msg_1", "type": "message", "content": []}
SSE_BODY = (
    b"event: message_start\n"
    b'data: {"type":"message_start","message":{"usage":{"input_tokens":3}}}\n'
    b"\n"
    b"event: content_block_delta\n"
    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}\n'
    b"\n"
    b"event: message_delta\n"
    b'data: {"type":"message_delta","usage":{"output_tokens":2}}\n'
    b"\n"
    b"event: message_stop\n"
    b'data: {"type":"message_stop"}\n'
    b"\n"
)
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
        base_urls={"anthropic": base},
        models={"claude-*": "upstream-model"},
    )


MESSAGES_URL = "https://upstream.example.com/v1/messages"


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
    assert result.error_message is None


async def test_an_error_body_message_is_carried_on_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(
            401, json={"error": {"message": "invalid api key"}}
        ),
    )

    result = await AnthropicUpstream().send(
        CanonicalRequest(original=BODY, model="claude-sonnet-4-5"),
        provider(),
        10.0,
    )

    assert result.status == 401
    assert result.error_message == "invalid api key"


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
    assert result.error_message is None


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
    assert MESSAGES_URL in error.value.message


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
    assert MESSAGES_URL in error.value.message


async def test_a_streaming_request_returns_events_and_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            content=SSE_BODY,
            headers={"content-type": "text/event-stream"},
        )

    install_transport(monkeypatch, handler)
    request = CanonicalRequest(
        original={**BODY, "stream": True},
        model="claude-sonnet-4-5",
        stream=True,
    ).with_upstream_model("upstream-model")

    result = await AnthropicUpstream().send(request, provider(), 10.0)

    assert isinstance(result, UpstreamStream)
    assert result.status == 200
    events = [event async for event in result.events]
    assert [event.event for event in events] == [
        "message_start",
        "content_block_delta",
        "message_delta",
        "message_stop",
    ]
    assert events[1] == SseEvent(
        event="content_block_delta",
        data={
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "hi"},
        },
    )
    assert result.usage.input_tokens == 3
    assert result.usage.output_tokens == 2
    payload = json.loads(seen[0].content)
    assert payload["stream"] is True
    assert payload["model"] == "upstream-model"


async def test_a_malformed_stream_event_is_a_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    malformed = b"event: content_block_delta\ndata: [1, 2]\n\n"
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=malformed,
            headers={"content-type": "text/event-stream"},
        ),
    )
    request = CanonicalRequest(
        original={**BODY, "stream": True}, model="claude-sonnet-4-5", stream=True
    )

    result = await AnthropicUpstream().send(request, provider(), 10.0)

    assert isinstance(result, UpstreamStream)
    with pytest.raises(UpstreamError) as error:
        [event async for event in result.events]

    assert error.value.status == 502
    assert "first" in error.value.message
    assert MESSAGES_URL in error.value.message


async def test_a_streaming_upstream_error_is_returned_for_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(429, json={"error": {"message": "slow down"}}),
    )
    request = CanonicalRequest(
        original={**BODY, "stream": True}, model="claude-sonnet-4-5", stream=True
    )

    result = await AnthropicUpstream().send(request, provider(), 10.0)

    assert isinstance(result, UpstreamResult)
    assert result.status == 429
    assert result.body == {"error": {"message": "slow down"}}
    assert result.error_message == "slow down"


async def test_count_tokens_posts_to_the_count_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"input_tokens": 42})

    install_transport(monkeypatch, handler)
    request = CanonicalRequest(
        original=BODY,
        model="claude-sonnet-4-5",
        headers={"anthropic-beta": "token-counting-2024-11-01"},
    ).with_upstream_model("upstream-model")

    result = await AnthropicUpstream().count_tokens(request, provider(), 10.0)

    assert str(seen[0].url) == "https://upstream.example.com/v1/messages/count_tokens"
    assert json.loads(seen[0].content)["model"] == "upstream-model"
    assert seen[0].headers["anthropic-beta"] == "token-counting-2024-11-01"
    assert result.status == 200
    assert result.body == {"input_tokens": 42}
    assert result.usage.input_tokens == 42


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
