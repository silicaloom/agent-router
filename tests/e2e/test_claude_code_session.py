"""A simulated Claude Code session through both upstream protocols.

Each run streams text and a tool call, returns a tool result, and receives a
final streaming answer, which is the round trip Claude Code performs for a
file read.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route

from .conftest import (
    MockUpstream,
    RecordedRequest,
    Recorder,
    RouterHarness,
    ServerThread,
)

TOOL_NAME = "read_file"
ARGUMENT_VALUE = "notes.txt"
RESULT_VALUE = "the notes are complete"
ASSISTANT_TEXT = "Checking the notes."
FINAL_TEXT = RESULT_VALUE
SYSTEM_PROMPT = "You are a careful coding assistant."

SCHEMA = {
    "type": "object",
    "properties": {"path": {"type": "string"}},
    "required": ["path"],
}

READ_TOOL = {
    "name": TOOL_NAME,
    "description": "Read a file",
    "input_schema": SCHEMA,
}

SESSION_REQUEST: dict[str, Any] = {
    "model": "claude-sonnet-4-5",
    "max_tokens": 64,
    "stream": True,
    "system": SYSTEM_PROMPT,
    "tools": [READ_TOOL],
    "tool_choice": {"type": "auto"},
    "messages": [{"role": "user", "content": "read the notes"}],
}


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _anthropic_text_stream(recorder: Recorder) -> Iterator[str]:
    yield _sse(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_session",
                "type": "message",
                "role": "assistant",
                "model": "upstream-model",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 14, "output_tokens": 0},
            },
        },
    )
    yield _sse(
        "content_block_start",
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
    )
    yield _sse(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": FINAL_TEXT},
        },
    )
    yield _sse("content_block_stop", {"type": "content_block_stop", "index": 0})
    yield _sse(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"input_tokens": 14, "output_tokens": 5},
        },
    )
    yield _sse("message_stop", {"type": "message_stop"})
    recorder.finished.set()


def _anthropic_tool_stream(recorder: Recorder) -> Iterator[str]:
    yield _sse(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_session",
                "type": "message",
                "role": "assistant",
                "model": "upstream-model",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 12, "output_tokens": 0},
            },
        },
    )
    yield _sse(
        "content_block_start",
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
    )
    yield _sse(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": ASSISTANT_TEXT},
        },
    )
    yield _sse("content_block_stop", {"type": "content_block_stop", "index": 0})
    yield _sse(
        "content_block_start",
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {
                "type": "tool_use",
                "id": "call_session",
                "name": TOOL_NAME,
                "input": {},
            },
        },
    )
    yield _sse(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '{"path": '},
        },
    )
    yield _sse(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": '"notes.txt"}'},
        },
    )
    yield _sse("content_block_stop", {"type": "content_block_stop", "index": 1})
    yield _sse(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use", "stop_sequence": None},
            "usage": {"input_tokens": 12, "output_tokens": 8},
        },
    )
    yield _sse("message_stop", {"type": "message_stop"})
    recorder.finished.set()


def _openai_chunk(
    delta: dict[str, Any], finish_reason: str | None = None
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-session",
        "object": "chat.completion.chunk",
        "model": "provider-reported-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def _openai_sse(data: dict[str, Any] | str) -> str:
    payload = data if isinstance(data, str) else json.dumps(data)
    return f"data: {payload}\n\n"


def _openai_usage(prompt: int, completion: int) -> dict[str, Any]:
    return {
        "id": "chatcmpl-session",
        "object": "chat.completion.chunk",
        "choices": [],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }


def _openai_tool_stream(recorder: Recorder) -> Iterator[str]:
    yield _openai_sse(_openai_chunk({"role": "assistant", "content": ""}))
    yield _openai_sse(_openai_chunk({"content": ASSISTANT_TEXT}))
    yield _openai_sse(
        _openai_chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_session",
                        "type": "function",
                        "function": {"name": TOOL_NAME, "arguments": ""},
                    }
                ]
            }
        )
    )
    yield _openai_sse(
        _openai_chunk(
            {"tool_calls": [{"index": 0, "function": {"arguments": '{"path": '}}]}
        )
    )
    yield _openai_sse(
        _openai_chunk(
            {"tool_calls": [{"index": 0, "function": {"arguments": '"notes.txt"}'}}]}
        )
    )
    yield _openai_sse(_openai_chunk({}, "tool_calls"))
    yield _openai_sse(_openai_usage(12, 8))
    yield _openai_sse("[DONE]")
    recorder.finished.set()


def _openai_text_stream(recorder: Recorder) -> Iterator[str]:
    yield _openai_sse(_openai_chunk({"role": "assistant", "content": ""}))
    yield _openai_sse(_openai_chunk({"content": FINAL_TEXT}))
    yield _openai_sse(_openai_chunk({}, "stop"))
    yield _openai_sse(_openai_usage(14, 5))
    yield _openai_sse("[DONE]")
    recorder.finished.set()


def _has_tool_result_anthropic(body: dict[str, Any]) -> bool:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return False
    return any(
        isinstance(block, dict) and block.get("type") == "tool_result"
        for message in messages
        if isinstance(message, dict) and isinstance(message.get("content"), list)
        for block in message["content"]
    )


def _has_tool_message_openai(body: dict[str, Any]) -> bool:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return False
    return any(
        isinstance(message, dict) and message.get("role") == "tool"
        for message in messages
    )


def start_session_mock_upstream() -> MockUpstream:
    """A mock that answers the session's two turns on both protocols."""
    recorder = Recorder()

    def record(request: Request, body: dict[str, Any]) -> None:
        recorder.requests.append(
            RecordedRequest(
                path=request.url.path, body=body, headers=dict(request.headers)
            )
        )

    async def messages(request: Request) -> StreamingResponse:
        body = await request.json()
        record(request, body)
        stream = (
            _anthropic_text_stream(recorder)
            if _has_tool_result_anthropic(body)
            else _anthropic_tool_stream(recorder)
        )
        return StreamingResponse(stream, media_type="text/event-stream")

    async def chat_completions(request: Request) -> StreamingResponse:
        body = await request.json()
        record(request, body)
        stream = (
            _openai_text_stream(recorder)
            if _has_tool_message_openai(body)
            else _openai_tool_stream(recorder)
        )
        return StreamingResponse(stream, media_type="text/event-stream")

    app = Starlette(
        routes=[
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/v1/chat/completions", chat_completions, methods=["POST"]),
        ]
    )
    return MockUpstream(server=ServerThread(app).start(), recorder=recorder)


def start_broken_tool_stream_upstream() -> MockUpstream:
    """An OpenAI-only mock whose streamed tool arguments are invalid JSON."""
    recorder = Recorder()

    async def chat_completions(request: Request) -> StreamingResponse:
        body = await request.json()
        recorder.requests.append(
            RecordedRequest(
                path=request.url.path, body=body, headers=dict(request.headers)
            )
        )
        return StreamingResponse(
            _broken_tool_stream(recorder), media_type="text/event-stream"
        )

    app = Starlette(
        routes=[Route("/v1/chat/completions", chat_completions, methods=["POST"])]
    )
    return MockUpstream(server=ServerThread(app).start(), recorder=recorder)


def _broken_tool_stream(recorder: Recorder) -> Iterator[str]:
    yield _openai_sse(_openai_chunk({"role": "assistant", "content": ""}))
    yield _openai_sse(
        _openai_chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_broken",
                        "type": "function",
                        "function": {
                            "name": TOOL_NAME,
                            "arguments": f'{{"path": "{ARGUMENT_VALUE}"',
                        },
                    }
                ]
            }
        )
    )
    yield _openai_sse(_openai_chunk({}, "tool_calls"))
    yield _openai_sse("[DONE]")
    recorder.finished.set()


def base_url(router: RouterHarness) -> str:
    return f"http://127.0.0.1:{router.config.port}"


def read_stream(
    router: RouterHarness, body: dict[str, Any]
) -> list[tuple[str | None, dict[str, Any]]]:
    events: list[tuple[str | None, dict[str, Any]]] = []
    with (
        httpx.Client(timeout=10) as client,
        client.stream(
            "POST",
            f"{base_url(router)}/v1/messages",
            headers={
                "authorization": f"Bearer {router.token}",
                "anthropic-version": "2023-06-01",
            },
            json=body,
        ) as response,
    ):
        assert response.status_code == 200
        event_name: str | None = None
        for line in response.iter_lines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data = json.loads(line.removeprefix("data:").strip())
                events.append((event_name, data))
    return events


def assistant_content(
    events: list[tuple[str | None, dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Rebuild the assistant message the way Claude Code accumulates it."""
    texts: list[str] = []
    tools: dict[int, dict[str, Any]] = {}
    fragments: dict[int, list[str]] = {}
    for _, data in events:
        if data.get("type") == "content_block_start":
            block = data["content_block"]
            if block["type"] == "tool_use":
                tools[data["index"]] = {
                    "type": "tool_use",
                    "id": block["id"],
                    "name": block["name"],
                    "input": {},
                }
                fragments[data["index"]] = []
        elif data.get("type") == "content_block_delta":
            delta = data["delta"]
            if delta["type"] == "text_delta":
                texts.append(delta["text"])
            elif delta["type"] == "input_json_delta":
                fragments[data["index"]].append(delta["partial_json"])
    for index, tool in tools.items():
        joined = "".join(fragments[index])
        tool["input"] = json.loads(joined) if joined else {}
    content: list[dict[str, Any]] = (
        [{"type": "text", "text": "".join(texts)}] if texts else []
    )
    return content + list(tools.values())


def session_body(assistant: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        **SESSION_REQUEST,
        "messages": [
            *SESSION_REQUEST["messages"],
            {"role": "assistant", "content": assistant},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_session",
                        "content": RESULT_VALUE,
                    }
                ],
            },
        ],
    }


def wait_for_records(router: RouterHarness, minimum: int = 2) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 5
    lines: list[str] = []
    while time.monotonic() < deadline:
        lines = router.log_path.read_text().splitlines()
        if len(lines) >= minimum:
            break
        time.sleep(0.05)
    return [json.loads(line) for line in lines]


@pytest.mark.parametrize("protocol", ["openai", "anthropic"])
def test_a_claude_code_session_completes_on_both_protocols(
    router_factory: Callable[..., RouterHarness], protocol: str
) -> None:
    upstream = start_session_mock_upstream()
    if protocol == "openai":
        router = router_factory(upstream=upstream, openai_base_url=upstream.base_url)
    else:
        router = router_factory(upstream=upstream, anthropic_base_url=upstream.base_url)

    first = read_stream(router, SESSION_REQUEST)
    assert [name for name, _ in first] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    [tool_start] = [
        data
        for _, data in first
        if data.get("type") == "content_block_start"
        and data["content_block"]["type"] == "tool_use"
    ]
    assert tool_start["content_block"]["id"] == "call_session"
    assert tool_start["content_block"]["name"] == TOOL_NAME
    [delta_event] = [data for _, data in first if data.get("type") == "message_delta"]
    assert delta_event["delta"]["stop_reason"] == "tool_use"
    assert delta_event["usage"] == {"input_tokens": 12, "output_tokens": 8}

    assistant = assistant_content(first)
    assert assistant == [
        {"type": "text", "text": ASSISTANT_TEXT},
        {
            "type": "tool_use",
            "id": "call_session",
            "name": TOOL_NAME,
            "input": {"path": ARGUMENT_VALUE},
        },
    ]

    second = read_stream(router, session_body(assistant))
    assert [name for name, _ in second] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    assert second[2][1]["delta"] == {"type": "text_delta", "text": FINAL_TEXT}
    [final_delta] = [data for _, data in second if data.get("type") == "message_delta"]
    assert final_delta["delta"]["stop_reason"] == "end_turn"
    assert final_delta["usage"] == {"input_tokens": 14, "output_tokens": 5}

    assert upstream.recorder.finished.is_set()
    first_request, second_request = upstream.recorder.requests
    if protocol == "openai":
        assert first_request.path == "/v1/chat/completions"
        assert first_request.body["messages"][0] == {
            "role": "system",
            "content": SYSTEM_PROMPT,
        }
        assert first_request.body["tools"] == [
            {
                "type": "function",
                "function": {
                    "name": TOOL_NAME,
                    "description": "Read a file",
                    "parameters": SCHEMA,
                },
            }
        ]
        assistant_message = next(
            message
            for message in second_request.body["messages"]
            if message.get("role") == "assistant" and message.get("tool_calls")
        )
        assert assistant_message["tool_calls"] == [
            {
                "id": "call_session",
                "type": "function",
                "function": {
                    "name": TOOL_NAME,
                    "arguments": '{"path":"notes.txt"}',
                },
            }
        ]
        tool_message = next(
            message
            for message in second_request.body["messages"]
            if message.get("role") == "tool"
        )
        assert tool_message == {
            "role": "tool",
            "tool_call_id": "call_session",
            "content": RESULT_VALUE,
        }
    else:
        assert first_request.path == "/v1/messages"
        assert first_request.body["system"] == SYSTEM_PROMPT
        assert first_request.body["tools"] == [READ_TOOL]
        assert _has_tool_result_anthropic(second_request.body)

    records = wait_for_records(router)
    assert [record["status"] for record in records] == [200, 200]
    assert [record["protocol"] for record in records] == [protocol, protocol]
    assert [record["stream"] for record in records] == [True, True]
    assert [record["input_tokens"] for record in records] == [12, 14]
    assert [record["output_tokens"] for record in records] == [8, 5]
    assert all(record["usage_estimated"] is False for record in records)

    contents = router.log_path.read_text()
    assert router.token not in contents
    assert router.api_key not in contents
    assert SYSTEM_PROMPT not in contents
    assert ARGUMENT_VALUE not in contents
    assert RESULT_VALUE not in contents


def test_invalid_streamed_tool_arguments_end_with_an_error_event(
    router_factory: Callable[..., RouterHarness],
) -> None:
    upstream = start_broken_tool_stream_upstream()
    router = router_factory(upstream=upstream, openai_base_url=upstream.base_url)

    events = read_stream(router, SESSION_REQUEST)

    assert events[-1] == (
        "error",
        {
            "type": "error",
            "error": {
                "type": "api_error",
                "message": "upstream returned a tool call with invalid JSON arguments",
            },
        },
    )
    assert not any(data.get("type") == "message_stop" for _, data in events)
    assert not any(data.get("type") == "message_delta" for _, data in events)
    assert events[-2][1] == {"type": "content_block_stop", "index": 0}

    [record] = wait_for_records(router, minimum=1)
    assert record["status"] == 200
    contents = router.log_path.read_text()
    assert ARGUMENT_VALUE not in contents
    assert router.token not in contents
    assert router.api_key not in contents
