from __future__ import annotations

import json
import math
from typing import Any

import pytest

from agent_router.adapters import CanonicalRequest, Usage
from agent_router.errors import RequestValidationError, UpstreamError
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

TOOL_REQUEST = {**REQUEST, "tools": [READ_TOOL]}


def test_tools_become_openai_function_definitions() -> None:
    body = to_openai_request(canonical(TOOL_REQUEST))

    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file",
                "parameters": SCHEMA,
            },
        }
    ]


@pytest.mark.parametrize(
    ("choice", "expected"),
    [
        ({"type": "auto"}, "auto"),
        ({"type": "any"}, "required"),
        ({"type": "none"}, "none"),
        (
            {"type": "tool", "name": "read_file"},
            {"type": "function", "function": {"name": "read_file"}},
        ),
    ],
)
def test_tool_choice_maps_to_its_openai_form(
    choice: dict[str, str], expected: Any
) -> None:
    body = to_openai_request(canonical({**TOOL_REQUEST, "tool_choice": choice}))

    assert body["tool_choice"] == expected


def test_disabled_parallel_tool_use_is_forwarded() -> None:
    choice = {"type": "auto", "disable_parallel_tool_use": True}

    body = to_openai_request(canonical({**TOOL_REQUEST, "tool_choice": choice}))

    assert body["tool_choice"] == "auto"
    assert body["parallel_tool_calls"] is False


def test_tool_use_blocks_become_assistant_tool_calls() -> None:
    body = to_openai_request(
        canonical(
            {
                "model": "claude-sonnet-4-5",
                "max_tokens": 64,
                "messages": [
                    {
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "reading the file"},
                            {
                                "type": "tool_use",
                                "id": "toolu_1",
                                "name": "read_file",
                                "input": {"path": "notes.txt"},
                            },
                        ],
                    }
                ],
            }
        )
    )

    assert body["messages"] == [
        {
            "role": "assistant",
            "content": "reading the file",
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path":"notes.txt"}',
                    },
                }
            ],
        }
    ]


def test_a_tool_use_only_assistant_message_has_null_content() -> None:
    body = to_openai_request(
        canonical(
            {
                "model": "claude-sonnet-4-5",
                "max_tokens": 64,
                "messages": [
                    {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "toolu_1",
                                "name": "read_file",
                                "input": {"path": "notes.txt"},
                            }
                        ],
                    }
                ],
            }
        )
    )

    assert body["messages"] == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path":"notes.txt"}',
                    },
                }
            ],
        }
    ]


def test_tool_results_become_tool_messages_before_the_user_text() -> None:
    body = to_openai_request(
        canonical(
            {
                "model": "claude-sonnet-4-5",
                "max_tokens": 64,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": "toolu_1",
                                "content": [
                                    {"type": "text", "text": "first line"},
                                    {"type": "text", "text": "second line"},
                                ],
                            },
                            {"type": "text", "text": "summarize that"},
                        ],
                    }
                ],
            }
        )
    )

    assert body["messages"] == [
        {
            "role": "tool",
            "tool_call_id": "toolu_1",
            "content": "first line\n\nsecond line",
        },
        {"role": "user", "content": "summarize that"},
    ]


def test_tool_calls_become_tool_use_blocks_with_parsed_input() -> None:
    response = {
        "id": "chatcmpl-tools",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "Let me check.",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path":"a.txt"}',
                            },
                        },
                        {
                            "id": "call_2",
                            "type": "function",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path":"b.txt"}',
                            },
                        },
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 6},
    }
    usage = response_usage(response, canonical())

    message = to_anthropic_response(response, model="route-model", usage=usage)

    assert message["content"] == [
        {"type": "text", "text": "Let me check."},
        {
            "type": "tool_use",
            "id": "call_1",
            "name": "read_file",
            "input": {"path": "a.txt"},
        },
        {
            "type": "tool_use",
            "id": "call_2",
            "name": "read_file",
            "input": {"path": "b.txt"},
        },
    ]
    assert message["stop_reason"] == "tool_use"


@pytest.mark.parametrize("arguments", ['{"path": "secret-path",', '["secret-path"]'])
def test_malformed_tool_arguments_are_a_502_without_the_arguments(
    arguments: str,
) -> None:
    response = {
        "id": "chatcmpl-tools",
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
                                "arguments": arguments,
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
    }

    with pytest.raises(UpstreamError) as error:
        to_anthropic_response(response, model="route-model", usage=Usage())

    assert error.value.status == 502
    assert "secret-path" not in error.value.message


def test_blank_tool_arguments_become_an_empty_input() -> None:
    response = {
        "id": "chatcmpl-tools",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "noop", "arguments": "  "},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
    }

    message = to_anthropic_response(response, model="route-model", usage=Usage())

    assert message["content"] == [
        {"type": "tool_use", "id": "call_1", "name": "noop", "input": {}}
    ]


def stream_chunk(
    delta: dict[str, Any],
    finish_reason: str | None = None,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    chunk: dict[str, Any] = {
        "id": "chatcmpl-tools",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    if usage is not None:
        chunk["choices"] = []
        chunk["usage"] = usage
    return chunk


def tool_fragment(
    index: int, *, id: str | None = None, **function: Any
) -> dict[str, Any]:
    fragment: dict[str, Any] = {
        "index": index,
        "type": "function",
        "function": function,
    }
    if id is not None:
        fragment["id"] = id
    return fragment


async def test_fragmented_tool_arguments_stream_as_input_json_deltas() -> None:
    usage = Usage()
    tool_stream = [
        stream_chunk({"role": "assistant", "content": ""}),
        stream_chunk({"content": "Let me read it."}),
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(0, id="call_1", name="read_file", arguments="")
                ]
            }
        ),
        stream_chunk({"tool_calls": [tool_fragment(0, arguments='{"path"')]}),
        stream_chunk({"tool_calls": [tool_fragment(0, arguments=':"notes.txt"}')]}),
        stream_chunk({}, "tool_calls"),
        stream_chunk(
            {},
            usage={"prompt_tokens": 9, "completion_tokens": 7, "total_tokens": 16},
        ),
    ]

    events = [
        event
        async for event in translate_stream(
            chunks(tool_stream), canonical(STREAM_REQUEST), usage
        )
    ]

    assert [event.event for event in events] == [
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
    assert events[4].data["index"] == 1
    assert events[4].data["content_block"] == {
        "type": "tool_use",
        "id": "call_1",
        "name": "read_file",
        "input": {},
    }
    fragments = [
        event.data["delta"]["partial_json"]
        for event in events
        if event.event == "content_block_delta"
        and event.data["delta"]["type"] == "input_json_delta"
    ]
    assert "".join(fragments) == '{"path":"notes.txt"}'
    assert json.loads("".join(fragments)) == {"path": "notes.txt"}
    assert events[7].data == {"type": "content_block_stop", "index": 1}
    assert events[8].data == {
        "type": "message_delta",
        "delta": {"stop_reason": "tool_use", "stop_sequence": None},
        "usage": {"input_tokens": 9, "output_tokens": 7},
    }
    assert events[-1].data == {"type": "message_stop"}
    assert usage.input_tokens == 9
    assert usage.output_tokens == 7


async def test_two_interleaved_tool_calls_each_get_their_own_block() -> None:
    interleaved = [
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(
                        0, id="call_1", name="read_file", arguments='{"path":'
                    )
                ]
            }
        ),
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(
                        1, id="call_2", name="read_file", arguments='{"path":'
                    )
                ]
            }
        ),
        stream_chunk({"tool_calls": [tool_fragment(0, arguments='"a.txt"}')]}),
        stream_chunk({"tool_calls": [tool_fragment(1, arguments='"b.txt"}')]}),
        stream_chunk({}, "tool_calls"),
    ]
    usage = Usage()

    events = [
        event
        async for event in translate_stream(
            chunks(interleaved), canonical(STREAM_REQUEST), usage
        )
    ]

    blocks = {
        event.data["index"]: event.data["content_block"]
        for event in events
        if event.event == "content_block_start"
    }
    assert blocks == {
        0: {
            "type": "tool_use",
            "id": "call_1",
            "name": "read_file",
            "input": {},
        },
        1: {
            "type": "tool_use",
            "id": "call_2",
            "name": "read_file",
            "input": {},
        },
    }
    arguments = {
        index: [
            event.data["delta"]["partial_json"]
            for event in events
            if event.event == "content_block_delta" and event.data["index"] == index
        ]
        for index in blocks
    }
    assert json.loads("".join(arguments[0])) == {"path": "a.txt"}
    assert json.loads("".join(arguments[1])) == {"path": "b.txt"}
    stops = [
        event.data["index"] for event in events if event.event == "content_block_stop"
    ]
    assert stops == [0, 1]
    [delta_event] = [event for event in events if event.event == "message_delta"]
    assert delta_event.data["delta"]["stop_reason"] == "tool_use"
    assert events[-1].data == {"type": "message_stop"}


async def test_text_after_tool_blocks_opens_a_new_block() -> None:
    resumed = [
        stream_chunk({"content": "before"}),
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(0, id="call_1", name="read_file", arguments="{}")
                ]
            }
        ),
        stream_chunk({"content": "after"}),
    ]

    events = [
        event
        async for event in translate_stream(
            chunks(resumed), canonical(STREAM_REQUEST), Usage()
        )
    ]

    starts = [
        (event.data["index"], event.data["content_block"]["type"])
        for event in events
        if event.event == "content_block_start"
    ]
    assert starts == [(0, "text"), (1, "tool_use"), (2, "text")]
    stops = [
        event.data["index"] for event in events if event.event == "content_block_stop"
    ]
    assert stops == [0, 1, 2]


async def test_invalid_final_tool_json_ends_the_stream_with_an_error_event() -> None:
    secret = "top-secret-path"
    usage = Usage()
    broken = [
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(
                        0,
                        id="call_1",
                        name="read_file",
                        arguments=f'{{"path": "{secret}"',
                    )
                ]
            }
        ),
        stream_chunk({}, "tool_calls"),
    ]

    events = [
        event
        async for event in translate_stream(
            chunks(broken), canonical(STREAM_REQUEST), usage
        )
    ]

    assert events[-1].event == "error"
    assert events[-1].data["type"] == "error"
    assert events[-1].data["error"]["type"] == "api_error"
    assert secret not in events[-1].data["error"]["message"]
    assert not any(event.event == "message_stop" for event in events)
    assert not any(event.event == "message_delta" for event in events)
    assert events[-2].event == "content_block_stop"


async def test_a_blank_arguments_fragment_is_never_sent_as_partial_json() -> None:
    blank = [
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(0, id="call_1", name="noop", arguments="   ")
                ]
            }
        ),
        stream_chunk({}, "tool_calls"),
    ]

    events = [
        event
        async for event in translate_stream(
            chunks(blank), canonical(STREAM_REQUEST), Usage()
        )
    ]

    assert not any(
        event.data.get("delta", {}).get("type") == "input_json_delta"
        for event in events
        if event.event == "content_block_delta"
    )
    assert [event.event for event in events] == [
        "message_start",
        "content_block_start",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]


async def test_a_tool_stream_without_usage_estimates_text_and_arguments() -> None:
    arguments = '{"path":"abcd.txt"}'
    tool_stream = [
        stream_chunk({"content": "hi"}),
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(0, id="call_1", name="read_file", arguments=arguments)
                ]
            }
        ),
        stream_chunk({}, "tool_calls"),
    ]
    request = canonical(
        {
            **STREAM_REQUEST,
            "system": "abcd",
            "messages": [{"role": "user", "content": "ef"}],
        }
    )
    usage = Usage()

    events = [
        event async for event in translate_stream(chunks(tool_stream), request, usage)
    ]

    [delta_event] = [event for event in events if event.event == "message_delta"]
    assert delta_event.data["usage"] == {
        "input_tokens": math.ceil(6 / 4),
        "output_tokens": math.ceil((len("hi") + len(arguments)) / 4),
    }
    assert usage.estimated is True
    assert usage.input_tokens == delta_event.data["usage"]["input_tokens"]
    assert usage.output_tokens == delta_event.data["usage"]["output_tokens"]


async def test_a_tool_fragment_after_a_closed_block_ends_with_an_error_event() -> None:
    reopened = [
        stream_chunk(
            {
                "tool_calls": [
                    tool_fragment(
                        0, id="call_1", name="read_file", arguments='{"path":'
                    )
                ]
            }
        ),
        stream_chunk({"content": "after"}),
        stream_chunk({"tool_calls": [tool_fragment(0, arguments='"a.txt"}')]}),
    ]

    events = [
        event
        async for event in translate_stream(
            chunks(reopened), canonical(STREAM_REQUEST), Usage()
        )
    ]

    assert [event.event for event in events] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "error",
    ]
    assert events[-1].data == {
        "type": "error",
        "error": {
            "type": "api_error",
            "message": "upstream sent a tool call fragment after its block closed",
        },
    }
    assert not any(event.event == "message_stop" for event in events)
