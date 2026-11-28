from __future__ import annotations

import math
from typing import Any

import pytest

from agent_router.adapters import CanonicalRequest, Usage
from agent_router.errors import RequestValidationError
from agent_router.translation.openai import (
    estimate_input_tokens,
    response_usage,
    to_anthropic_response,
    to_openai_request,
    translate_stream,
)

REQUEST = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 64,
    "system": [
        {"type": "text", "text": "be brief"},
        {"type": "text", "text": "answer in English"},
    ],
    "messages": [
        {"role": "user", "content": "hello"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "text", "text": "there"},
            ],
        },
    ],
    "temperature": 0.2,
    "top_p": 0.9,
    "stop_sequences": ["STOP"],
}

OPENAI_RESPONSE = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "model": "provider-reported-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "hello from openai"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11},
}


def canonical(
    body: dict[str, Any] = REQUEST,
    headers: dict[str, str] | None = None,
    upstream_model: str = "upstream-model",
) -> CanonicalRequest:
    request = CanonicalRequest(
        original=body,
        model=str(body["model"]),
        stream=bool(body.get("stream", False)),
        headers=headers or {},
    )
    return request.with_upstream_model(upstream_model)


def test_system_and_text_messages_become_openai_messages() -> None:
    body = to_openai_request(canonical())

    assert body["model"] == "upstream-model"
    assert body["messages"] == [
        {"role": "system", "content": "be brief\n\nanswer in English"},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi\n\nthere"},
    ]


def test_scalar_fields_are_mapped_and_n_is_one() -> None:
    body = to_openai_request(canonical())

    assert body["max_tokens"] == 64
    assert body["n"] == 1
    assert body["temperature"] == 0.2
    assert body["top_p"] == 0.9
    assert body["stop"] == ["STOP"]
    assert "stop_sequences" not in body


def test_a_string_system_prompt_is_one_message() -> None:
    body = to_openai_request(canonical({**REQUEST, "system": "be nice"}))

    assert body["messages"][0] == {"role": "system", "content": "be nice"}


@pytest.mark.parametrize("block_type", ["image", "document", "audio"])
def test_unsupported_media_blocks_are_named(block_type: str) -> None:
    block = {"type": block_type, "source": {"type": "base64", "data": "AAAA"}}
    body = {
        **REQUEST,
        "messages": [{"role": "user", "content": [block]}],
    }

    with pytest.raises(RequestValidationError) as error:
        to_openai_request(canonical(body))

    assert block_type in str(error.value)


def test_anthropic_only_fields_are_ignored() -> None:
    body = {
        **REQUEST,
        "system": [
            {
                "type": "text",
                "text": "be brief",
                "cache_control": {"type": "ephemeral"},
            }
        ],
        "thinking": {"type": "enabled", "budget_tokens": 1024},
        "metadata": {"user_id": "someone"},
    }

    translated = to_openai_request(
        canonical(body, headers={"anthropic-beta": "tools-2024-04-04"})
    )

    assert translated["messages"][0]["content"] == "be brief"
    for field in ("cache_control", "thinking", "metadata", "anthropic-beta"):
        assert field not in repr(translated)


@pytest.mark.parametrize(
    ("finish_reason", "stop_reason"),
    [
        ("stop", "end_turn"),
        ("length", "max_tokens"),
        ("content_filter", "end_turn"),
        ("tool_calls", "tool_use"),
    ],
)
def test_finish_reasons_become_stop_reasons(
    finish_reason: str, stop_reason: str
) -> None:
    response = {
        **OPENAI_RESPONSE,
        "choices": [{**OPENAI_RESPONSE["choices"][0], "finish_reason": finish_reason}],
    }
    usage = response_usage(response, canonical())

    message = to_anthropic_response(response, model="route-model", usage=usage)

    assert message["stop_reason"] == stop_reason


def test_a_chat_completion_becomes_an_anthropic_message() -> None:
    usage = response_usage(OPENAI_RESPONSE, canonical())

    message = to_anthropic_response(OPENAI_RESPONSE, model="route-model", usage=usage)

    assert message == {
        "id": "chatcmpl-1",
        "type": "message",
        "role": "assistant",
        "model": "route-model",
        "content": [{"type": "text", "text": "hello from openai"}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 7, "output_tokens": 4},
    }
    assert message["usage"]["input_tokens"] == usage.input_tokens
    assert message["usage"]["output_tokens"] == usage.output_tokens
    assert usage.estimated is False


def test_missing_usage_is_estimated_from_characters() -> None:
    response = {"id": "chatcmpl-2", "choices": OPENAI_RESPONSE["choices"]}
    request = canonical(
        {
            **REQUEST,
            "system": [{"type": "text", "text": "abcdefgh"}],
            "messages": [{"role": "user", "content": "abc"}],
        }
    )

    usage = response_usage(response, request)

    assert usage.input_tokens == math.ceil(11 / 4)
    assert usage.output_tokens == math.ceil(len("hello from openai") / 4)
    assert usage.estimated is True

    message = to_anthropic_response(response, model="route-model", usage=usage)
    assert message["usage"] == {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
    }


def test_partial_usage_estimates_only_the_missing_side() -> None:
    response = {
        **OPENAI_RESPONSE,
        "usage": {"prompt_tokens": 9},
    }

    usage = response_usage(response, canonical())

    assert usage.input_tokens == 9
    assert usage.output_tokens == math.ceil(len("hello from openai") / 4)
    assert usage.estimated is True


def test_input_tokens_are_estimated_from_request_text() -> None:
    request = canonical(
        {
            "model": "claude-sonnet-4-5",
            "max_tokens": 8,
            "system": "abcde",
            "messages": [
                {"role": "user", "content": "abc"},
                {"role": "assistant", "content": [{"type": "text", "text": "abc"}]},
            ],
        }
    )

    assert estimate_input_tokens(request) == math.ceil(11 / 4)


def test_estimates_count_characters_not_join_separators() -> None:
    request = canonical(
        {
            "model": "claude-sonnet-4-5",
            "max_tokens": 8,
            "system": [
                {"type": "text", "text": "ab"},
                {"type": "text", "text": "cd"},
            ],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "ef"},
                        {"type": "text", "text": "gh"},
                    ],
                }
            ],
        }
    )

    assert estimate_input_tokens(request) == 2


def test_missing_choices_are_empty_content() -> None:
    response = {
        "id": "chatcmpl-3",
        "usage": {"prompt_tokens": 1, "completion_tokens": 0},
    }
    usage = response_usage(response, canonical())

    message = to_anthropic_response(response, model="route-model", usage=usage)

    assert message["content"] == []
    assert message["stop_reason"] == "end_turn"


STREAM_REQUEST = {**REQUEST, "stream": True}

STREAM_CHUNKS: list[dict[str, Any]] = [
    {
        "id": "chatcmpl-stream",
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant", "content": ""},
                "finish_reason": None,
            }
        ],
    },
    {
        "id": "chatcmpl-stream",
        "choices": [
            {"index": 0, "delta": {"content": "hello "}, "finish_reason": None}
        ],
    },
    {
        "id": "chatcmpl-stream",
        "choices": [{"index": 0, "delta": {"content": "world"}, "finish_reason": None}],
    },
    {
        "id": "chatcmpl-stream",
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    },
    {
        "id": "chatcmpl-stream",
        "choices": [],
        "usage": {"prompt_tokens": 7, "completion_tokens": 4, "total_tokens": 11},
    },
]


async def chunks(items: list[dict[str, Any]]) -> Any:
    for item in items:
        yield item


def test_a_streaming_request_sets_stream_and_usage_options() -> None:
    body = to_openai_request(canonical(STREAM_REQUEST))

    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["n"] == 1
    assert "stream_options" not in to_openai_request(canonical())


async def test_stream_chunks_become_anthropic_events() -> None:
    usage = Usage()

    events = [
        event
        async for event in translate_stream(
            chunks(STREAM_CHUNKS), canonical(STREAM_REQUEST), usage
        )
    ]

    assert [event.event for event in events] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    assert events[0].data["message"]["model"] == "upstream-model"
    assert events[0].data["message"]["usage"] == {
        "input_tokens": 0,
        "output_tokens": 0,
    }
    assert events[1].data["index"] == 0
    assert events[1].data["content_block"] == {"type": "text", "text": ""}
    assert [
        event.data["delta"]["text"]
        for event in events
        if event.event == "content_block_delta"
    ] == ["hello ", "world"]
    assert events[4].data == {"type": "content_block_stop", "index": 0}
    assert events[5].data == {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
        "usage": {"input_tokens": 7, "output_tokens": 4},
    }
    assert events[6].data == {"type": "message_stop"}
    assert usage.input_tokens == 7
    assert usage.output_tokens == 4
    assert usage.estimated is False


async def test_a_stream_finish_reason_sets_the_stop_reason() -> None:
    events = [
        event
        async for event in translate_stream(
            chunks(
                [
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": "hi"},
                                "finish_reason": None,
                            }
                        ]
                    },
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}]},
                ]
            ),
            canonical(STREAM_REQUEST),
            Usage(),
        )
    ]

    [delta_event] = [event for event in events if event.event == "message_delta"]
    assert delta_event.data["delta"]["stop_reason"] == "max_tokens"


async def test_a_stream_without_usage_estimates_both_sides() -> None:
    request = canonical(
        {
            **STREAM_REQUEST,
            "system": "abcdefgh",
            "messages": [{"role": "user", "content": "abc"}],
        }
    )
    usage = Usage()

    events = [
        event
        async for event in translate_stream(chunks(STREAM_CHUNKS[:4]), request, usage)
    ]

    [delta_event] = [event for event in events if event.event == "message_delta"]
    assert delta_event.data["usage"] == {
        "input_tokens": math.ceil(11 / 4),
        "output_tokens": math.ceil(len("hello world") / 4),
    }
    assert usage.estimated is True
    assert usage.input_tokens == delta_event.data["usage"]["input_tokens"]
    assert usage.output_tokens == delta_event.data["usage"]["output_tokens"]
