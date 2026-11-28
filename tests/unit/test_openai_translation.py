from __future__ import annotations

import math
from typing import Any

import pytest

from agent_router.adapters import CanonicalRequest
from agent_router.errors import RequestValidationError
from agent_router.translation.openai import (
    estimate_input_tokens,
    response_usage,
    to_anthropic_response,
    to_openai_request,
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
