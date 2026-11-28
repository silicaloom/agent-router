from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx

from .conftest import RouterHarness, start_mock_openai_upstream

SCHEMA = {
    "type": "object",
    "properties": {"path": {"type": "string"}},
    "required": ["path"],
}

READ_TOOL = {
    "name": "read_file",
    "description": "Read a file",
    "input_schema": SCHEMA,
}

ARGUMENT_VALUE = "notes.txt"
RESULT_VALUE = "the notes are complete"

TOOL_CALL_RESPONSE = {
    "id": "chatcmpl-tools",
    "object": "chat.completion",
    "model": "provider-reported-model",
    "choices": [
        {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps(
                                {"path": ARGUMENT_VALUE}, separators=(",", ":")
                            ),
                        },
                    }
                ],
            },
            "finish_reason": "tool_calls",
        }
    ],
    "usage": {"prompt_tokens": 9, "completion_tokens": 6, "total_tokens": 15},
}

FINAL_RESPONSE = {
    "id": "chatcmpl-final",
    "object": "chat.completion",
    "model": "provider-reported-model",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": RESULT_VALUE},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
}

BASE_REQUEST: dict[str, Any] = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 64,
    "system": [{"type": "text", "text": "be brief"}],
    "tools": [READ_TOOL],
    "tool_choice": {"type": "auto"},
    "messages": [{"role": "user", "content": "read the notes"}],
}


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


def messages(router: RouterHarness, body: dict[str, Any]) -> httpx.Response:
    return httpx.post(
        f"{base_url(router)}/v1/messages",
        headers={
            "authorization": f"Bearer {router.token}",
            "anthropic-version": "2023-06-01",
        },
        json=body,
        timeout=10,
    )


def openai_only(
    router_factory: Callable[..., RouterHarness],
    response_body: Callable[[dict[str, Any]], dict[str, Any]],
) -> RouterHarness:
    upstream = start_mock_openai_upstream(response_body)
    return router_factory(upstream=upstream, openai_base_url=upstream.base_url)


def test_a_tool_round_trip_through_an_openai_only_provider(
    router_factory: Callable[..., RouterHarness],
) -> None:
    def respond(body: dict[str, Any]) -> dict[str, Any]:
        if any(message.get("role") == "tool" for message in body["messages"]):
            return FINAL_RESPONSE
        return TOOL_CALL_RESPONSE

    router = openai_only(router_factory, respond)

    first = messages(router, BASE_REQUEST)
    assert first.status_code == 200
    [tool_use] = first.json()["content"]
    assert tool_use == {
        "type": "tool_use",
        "id": "call_1",
        "name": "read_file",
        "input": {"path": ARGUMENT_VALUE},
    }
    assert first.json()["stop_reason"] == "tool_use"

    second_body = {
        **BASE_REQUEST,
        "messages": [
            *BASE_REQUEST["messages"],
            {"role": "assistant", "content": first.json()["content"]},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_1",
                        "content": RESULT_VALUE,
                    }
                ],
            },
        ],
    }
    second = messages(router, second_body)
    assert second.status_code == 200
    assert second.json()["content"] == [{"type": "text", "text": RESULT_VALUE}]
    assert second.json()["stop_reason"] == "end_turn"

    assert router.upstream is not None
    first_request, second_request = router.upstream.recorder.requests
    assert first_request.path == "/v1/chat/completions"
    assert first_request.body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file",
                "parameters": SCHEMA,
            },
        }
    ]
    assert first_request.body["tool_choice"] == "auto"
    assert second_request.body["messages"] == [
        {"role": "system", "content": "be brief"},
        {"role": "user", "content": "read the notes"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps(
                            {"path": ARGUMENT_VALUE}, separators=(",", ":")
                        ),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": RESULT_VALUE},
    ]

    contents = router.log_path.read_text()
    assert ARGUMENT_VALUE not in contents
    assert RESULT_VALUE not in contents
    assert "be brief" not in contents


def test_malformed_tool_arguments_return_502_without_leaking_them(
    router_factory: Callable[..., RouterHarness],
) -> None:
    secret = "top-secret-path"
    response = {
        "id": "chatcmpl-bad",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": f'{{"path": "{secret}"',
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    }
    upstream = start_mock_openai_upstream(response)
    router = router_factory(upstream=upstream, openai_base_url=upstream.base_url)

    response_http = messages(router, BASE_REQUEST)

    assert response_http.status_code == 502
    assert response_http.json()["error"]["type"] == "api_error"
    assert secret not in response_http.json()["error"]["message"]

    [record] = [json.loads(line) for line in router.log_path.read_text().splitlines()]
    assert record["status"] == 502
    assert record["error"] == "api_error"
    assert secret not in router.log_path.read_text()
