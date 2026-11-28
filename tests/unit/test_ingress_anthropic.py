from __future__ import annotations

import pytest

from agent_router.errors import RequestValidationError
from agent_router.ingress.anthropic import AnthropicIngress

BODY = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 256,
    "system": [{"type": "text", "text": "be helpful"}],
    "messages": [{"role": "user", "content": "hello"}],
    "tools": [
        {
            "name": "read_file",
            "description": "read a file",
            "input_schema": {"type": "object", "properties": {}},
        }
    ],
}


def test_parse_preserves_the_original_request() -> None:
    request = AnthropicIngress().parse(BODY, {})

    assert request.model == "claude-sonnet-4-5"
    assert request.stream is False
    assert request.upstream_model is None
    assert request.headers == {}
    assert request.original == BODY
    assert request.original["system"] == BODY["system"]
    assert request.original["tools"] == BODY["tools"]


def test_parse_keeps_only_the_anthropic_protocol_headers() -> None:
    request = AnthropicIngress().parse(
        BODY,
        {
            "Anthropic-Version": "2023-06-01",
            "anthropic-beta": "tools-2024-04-04",
            "authorization": "Bearer client-token",
            "cookie": "session=value",
        },
    )

    assert request.headers == {
        "anthropic-version": "2023-06-01",
        "anthropic-beta": "tools-2024-04-04",
    }


def test_parse_reads_the_stream_flag() -> None:
    request = AnthropicIngress().parse({**BODY, "stream": True}, {})

    assert request.stream is True


def test_parse_rejects_a_missing_model() -> None:
    with pytest.raises(RequestValidationError) as error:
        AnthropicIngress().parse({k: v for k, v in BODY.items() if k != "model"}, {})

    assert "model" in str(error.value)


def test_parse_rejects_malformed_messages() -> None:
    with pytest.raises(RequestValidationError) as error:
        AnthropicIngress().parse({**BODY, "messages": "hello"}, {})

    assert "messages" in str(error.value)


def test_encode_message_returns_the_anthropic_body_unchanged() -> None:
    message = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "content": [{"type": "text", "text": "hello"}],
    }

    assert AnthropicIngress().encode_message(message) == message
