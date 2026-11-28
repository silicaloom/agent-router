"""Translate Anthropic Messages to OpenAI Chat Completions and back.

Text, tool calls, and fragmented streaming tool arguments are translated.
The module is pure; the upstream adapter owns the HTTP call.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from ..adapters import CanonicalRequest, SseEvent, Usage
from ..errors import RequestValidationError, UpstreamError

logger = logging.getLogger(__name__)

_UNSUPPORTED_BLOCKS = ("image", "document", "audio")

_INVALID_TOOL_ARGUMENTS = "upstream returned a tool call with invalid JSON arguments"

_NON_OBJECT_TOOL_ARGUMENTS = (
    "upstream returned a tool call whose arguments are not an object"
)

_LATE_TOOL_FRAGMENT = "upstream sent a tool call fragment after its block closed"

_TOOL_CHOICES = {"auto": "auto", "any": "required", "none": "none"}

_STOP_REASONS = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "content_filter": "end_turn",
}


def to_openai_request(request: CanonicalRequest) -> dict[str, Any]:
    """Build the Chat Completions body for a canonical request.

    ``cache_control``, ``thinking``, ``metadata``, and the protocol headers
    never reach this body: the translation reads only the text fields it
    needs, so those Anthropic-only inputs cannot fail the request (R34).
    """
    body = request.original
    messages: list[dict[str, Any]] = []
    system = _system_text(body.get("system"))
    if system:
        messages.append({"role": "system", "content": system})
    messages.extend(_messages(body.get("messages")))

    payload: dict[str, Any] = {
        "model": request.upstream_model or request.model,
        "messages": messages,
        "n": 1,
    }
    if request.stream:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}

    max_tokens = body.get("max_tokens")
    if _is_int(max_tokens):
        payload["max_tokens"] = max_tokens
    for key in ("temperature", "top_p"):
        value = body.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            payload[key] = value
    stop = body.get("stop_sequences")
    if isinstance(stop, list) and stop:
        payload["stop"] = stop

    tools = _tools(body.get("tools"))
    if tools:
        payload["tools"] = tools
    _add_tool_choice(body.get("tool_choice"), payload)
    return payload


def to_anthropic_response(
    response: dict[str, Any], *, model: str, usage: Usage
) -> dict[str, Any]:
    """Build the Anthropic Message body from a non-streaming completion."""
    first = _first_choice(response)
    stop_reason = _stop_reason(first.get("finish_reason"))

    identity = response.get("id")
    content = _content_blocks(first.get("message"))
    return {
        "id": identity if isinstance(identity, str) and identity else "msg_translated",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.input_tokens or 0,
            "output_tokens": usage.output_tokens or 0,
        },
    }


def response_usage(response: dict[str, Any], request: CanonicalRequest) -> Usage:
    """Map ``usage``, estimating from characters when the upstream omits it."""
    usage = Usage()
    source = response.get("usage")
    if isinstance(source, dict):
        _apply_openai_usage(usage, source)
    if usage.input_tokens is None:
        usage.input_tokens = estimate_input_tokens(request)
        usage.estimated = True
    if usage.output_tokens is None:
        usage.output_tokens = _estimate(len(_response_text(response)))
        usage.estimated = True
    return usage


async def translate_stream(
    chunks: AsyncIterator[dict[str, Any]],
    request: CanonicalRequest,
    usage: Usage,
) -> AsyncIterator[SseEvent]:
    """Turn OpenAI completion chunks into Anthropic stream events.

    ``message_start`` is yielded before the first chunk arrives, so the client
    sees the stream open immediately. Text blocks open on the first non-empty
    text fragment, tool blocks on the first fragment for an OpenAI tool index.
    Text closes every open tool block before it opens a block of its own, and
    all blocks close before ``message_delta``, which carries the final usage
    that the request log records (R32, R33). Tool blocks stay open together
    until the stream ends, so two interleaved calls keep their own indices.
    """
    yield SseEvent(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_translated",
                "type": "message",
                "role": "assistant",
                "model": request.upstream_model or request.model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        },
    )

    next_index = 0
    text_index: int | None = None
    tools: dict[int, _ToolState] = {}
    open_tools: list[int] = []
    finish_reason: str | None = None
    output_characters = 0

    async for chunk in chunks:
        source = chunk.get("usage")
        if isinstance(source, dict):
            _apply_openai_usage(usage, source)
        choice = _stream_choice(chunk)
        if choice is None:
            continue
        reason = choice.get("finish_reason")
        if isinstance(reason, str):
            finish_reason = reason
        delta = choice.get("delta")

        content = _get(delta, "content")
        if isinstance(content, str) and content:
            for upstream_index in open_tools:
                yield _stop_block(tools[upstream_index].index)
                tools[upstream_index].closed = True
            open_tools.clear()
            if text_index is None:
                text_index = next_index
                next_index += 1
                yield SseEvent(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": text_index,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
            output_characters += len(content)
            yield SseEvent(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": text_index,
                    "delta": {"type": "text_delta", "text": content},
                },
            )

        calls = _get(delta, "tool_calls")
        if not isinstance(calls, list):
            continue
        if text_index is not None:
            yield _stop_block(text_index)
            text_index = None
        for fragment in calls:
            if not isinstance(fragment, dict):
                continue
            tool_index = fragment.get("index")
            if not isinstance(tool_index, int) or isinstance(tool_index, bool):
                continue
            state = tools.get(tool_index)
            function = fragment.get("function")
            arguments = _get(function, "arguments")
            if state is not None and state.closed:
                stop_events: list[SseEvent] = []
                if text_index is not None:
                    stop_events.append(_stop_block(text_index))
                    text_index = None
                for open_index in open_tools:
                    tools[open_index].closed = True
                    stop_events.append(_stop_block(tools[open_index].index))
                open_tools.clear()
                for event in stop_events:
                    yield event
                yield _error_event(_LATE_TOOL_FRAGMENT)
                return
            if state is None:
                identity = fragment.get("id")
                name = _get(function, "name")
                state = _ToolState(
                    index=next_index,
                    id=identity if isinstance(identity, str) else "",
                    name=name if isinstance(name, str) else "",
                )
                tools[tool_index] = state
                open_tools.append(tool_index)
                next_index += 1
                yield SseEvent(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": state.index,
                        "content_block": {
                            "type": "tool_use",
                            "id": state.id,
                            "name": state.name,
                            "input": {},
                        },
                    },
                )
            if not isinstance(arguments, str) or not arguments:
                continue
            state.fragments.append(arguments)
            output_characters += len(arguments)
            if state.emitted:
                yield _input_delta(state, arguments)
            elif arguments.strip():
                # Hold leading whitespace fragments until text arrives, so a
                # blank argument string never reaches the client as invalid
                # partial JSON; the non-streaming path maps it to an empty
                # object (R31, R37).
                state.emitted = True
                yield _input_delta(state, "".join(state.fragments))

    if text_index is not None:
        yield _stop_block(text_index)
        text_index = None
    for state in sorted(tools.values(), key=lambda item: item.index):
        if not state.closed:
            yield _stop_block(state.index)
            state.closed = True

    if usage.input_tokens is None:
        usage.input_tokens = estimate_input_tokens(request)
        usage.estimated = True
    if usage.output_tokens is None:
        usage.output_tokens = _estimate(output_characters)
        usage.estimated = True

    for state in tools.values():
        error = _tool_arguments_error("".join(state.fragments))
        if error is not None:
            yield _error_event(error)
            return

    yield SseEvent(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {
                "stop_reason": _stop_reason(finish_reason),
                "stop_sequence": None,
            },
            "usage": {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
            },
        },
    )
    yield SseEvent("message_stop", {"type": "message_stop"})


@dataclass
class _ToolState:
    """One Anthropic tool_use block assembled from OpenAI fragments."""

    index: int
    id: str
    name: str
    fragments: list[str] = field(default_factory=list)
    emitted: bool = False
    closed: bool = False


def _stop_block(index: int) -> SseEvent:
    return SseEvent(
        "content_block_stop", {"type": "content_block_stop", "index": index}
    )


def _input_delta(state: _ToolState, arguments: str) -> SseEvent:
    return SseEvent(
        "content_block_delta",
        {
            "type": "content_block_delta",
            "index": state.index,
            "delta": {"type": "input_json_delta", "partial_json": arguments},
        },
    )


def _error_event(message: str) -> SseEvent:
    return SseEvent(
        "error", {"type": "error", "error": {"type": "api_error", "message": message}}
    )


def _tool_arguments_error(arguments: str) -> str | None:
    """Return the error text for invalid final arguments, or ``None``.

    The text never repeats the arguments, as the non-streaming path also
    guarantees (R37).
    """
    if not arguments.strip():
        return None
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return _INVALID_TOOL_ARGUMENTS
    if not isinstance(parsed, dict):
        return _NON_OBJECT_TOOL_ARGUMENTS
    return None


def _stop_reason(finish_reason: Any) -> str:
    if finish_reason == "content_filter":
        logger.warning("upstream finished with content_filter; using end_turn")
    if isinstance(finish_reason, str):
        return _STOP_REASONS.get(finish_reason, "end_turn")
    return "end_turn"


def _apply_openai_usage(usage: Usage, source: dict[str, Any]) -> None:
    input_tokens = _count(source.get("prompt_tokens"))
    if input_tokens is not None:
        usage.input_tokens = input_tokens
    output_tokens = _count(source.get("completion_tokens"))
    if output_tokens is not None:
        usage.output_tokens = output_tokens


def _stream_choice(chunk: dict[str, Any]) -> dict[str, Any] | None:
    choices = chunk.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return choices[0]
    return None


def estimate_input_tokens(request: CanonicalRequest) -> int:
    """Estimate the request's input tokens from its text characters (R33)."""
    return _estimate(_request_characters(request.original))


def _estimate(characters: int) -> int:
    return math.ceil(characters / 4)


def _system_text(system: Any) -> str:
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        return _text_of_blocks(system)
    return ""


def _messages(messages: Any) -> list[dict[str, Any]]:
    translated: list[dict[str, Any]] = []
    if not isinstance(messages, list):
        return translated
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "assistant":
            _add_assistant_message(translated, message.get("content"))
        elif role == "user":
            _add_user_messages(translated, message.get("content"))
    return translated


def _add_assistant_message(translated: list[dict[str, Any]], content: Any) -> None:
    if isinstance(content, str):
        if content:
            translated.append({"role": "assistant", "content": content})
        return
    if not isinstance(content, list):
        return
    texts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        _reject_unsupported(block)
        block_type = block.get("type")
        if block_type == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block_type == "tool_use":
            tool_calls.append(_tool_call(block))
    if not texts and not tool_calls:
        return
    message: dict[str, Any] = {
        "role": "assistant",
        "content": "\n\n".join(texts) if texts else None,
    }
    if tool_calls:
        message["tool_calls"] = tool_calls
    translated.append(message)


def _add_user_messages(translated: list[dict[str, Any]], content: Any) -> None:
    if isinstance(content, str):
        if content:
            translated.append({"role": "user", "content": content})
        return
    if not isinstance(content, list):
        return
    texts: list[str] = []
    results: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        _reject_unsupported(block)
        block_type = block.get("type")
        if block_type == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block_type == "tool_result":
            results.append(
                {
                    "role": "tool",
                    "tool_call_id": block.get("tool_use_id"),
                    "content": _tool_result_text(block.get("content")),
                }
            )
    translated.extend(results)
    if texts:
        translated.append({"role": "user", "content": "\n\n".join(texts)})


def _tool_call(block: dict[str, Any]) -> dict[str, Any]:
    arguments = block.get("input")
    return {
        "id": block.get("id"),
        "type": "function",
        "function": {
            "name": block.get("name"),
            "arguments": json.dumps(
                arguments if isinstance(arguments, dict) else {},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        },
    }


def _tool_result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return _text_of_blocks(content)
    return ""


def _text_of_blocks(blocks: list[Any]) -> str:
    texts: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        _reject_unsupported(block)
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
    return "\n\n".join(texts)


def _reject_unsupported(block: dict[str, Any]) -> None:
    block_type = block.get("type")
    if block_type in _UNSUPPORTED_BLOCKS:
        raise RequestValidationError(
            f"content block type {block_type!r} is not supported"
            " on the OpenAI-compatible protocol"
        )


def _tools(tools: Any) -> list[dict[str, Any]]:
    if not isinstance(tools, list):
        return []
    definitions: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
            continue
        function: dict[str, Any] = {"name": tool["name"]}
        if isinstance(tool.get("description"), str):
            function["description"] = tool["description"]
        if isinstance(tool.get("input_schema"), dict):
            function["parameters"] = tool["input_schema"]
        definitions.append({"type": "function", "function": function})
    return definitions


def _add_tool_choice(choice: Any, payload: dict[str, Any]) -> None:
    if not isinstance(choice, dict):
        return
    kind = choice.get("type")
    if isinstance(kind, str) and kind in _TOOL_CHOICES:
        payload["tool_choice"] = _TOOL_CHOICES[kind]
    elif kind == "tool" and isinstance(choice.get("name"), str):
        payload["tool_choice"] = {
            "type": "function",
            "function": {"name": choice["name"]},
        }
    if choice.get("disable_parallel_tool_use") is True:
        payload["parallel_tool_calls"] = False


def _request_characters(body: dict[str, Any]) -> int:
    """Text characters the request carries, for the input-token estimate.

    Unsupported blocks are skipped rather than rejected: estimating must not
    fail a request that the message path would reject later.
    """
    total = 0
    system = body.get("system")
    if isinstance(system, str):
        total += len(system)
    elif isinstance(system, list):
        total += _lenient_characters(system)
    messages = body.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                total += len(content)
            elif isinstance(content, list):
                total += _lenient_characters(content)
    return total


def _lenient_characters(blocks: list[Any]) -> int:
    """Text characters in blocks, ignoring the unsupported ones."""
    return sum(
        len(block["text"])
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    )


def _first_choice(response: dict[str, Any]) -> dict[str, Any]:
    choices = response.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        return choices[0]
    return {}


def _message_text(choice: dict[str, Any]) -> str:
    message = choice.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    return content if isinstance(content, str) else ""


def _content_blocks(message: Any) -> list[dict[str, Any]]:
    """Map an OpenAI assistant message to Anthropic content blocks."""
    if not isinstance(message, dict):
        return []
    blocks: list[dict[str, Any]] = []
    text = message.get("content")
    if isinstance(text, str) and text:
        blocks.append({"type": "text", "text": text})
    calls = message.get("tool_calls")
    if isinstance(calls, list):
        for call in calls:
            block = _tool_use_block(call)
            if block is not None:
                blocks.append(block)
    return blocks


def _tool_use_block(call: Any) -> dict[str, Any] | None:
    if not isinstance(call, dict):
        return None
    function = call.get("function")
    if not isinstance(function, dict):
        return None
    name = function.get("name")
    if not isinstance(name, str) or not name:
        return None
    identity = call.get("id")
    return {
        "type": "tool_use",
        "id": identity if isinstance(identity, str) else "",
        "name": name,
        "input": _tool_input(function.get("arguments")),
    }


def _tool_input(arguments: Any) -> dict[str, Any]:
    """Parse the argument string without ever echoing it in an error (R37)."""
    if not isinstance(arguments, str) or not arguments.strip():
        return {}
    try:
        parsed = json.loads(arguments)
    except ValueError:
        raise UpstreamError(502, _INVALID_TOOL_ARGUMENTS) from None
    if not isinstance(parsed, dict):
        raise UpstreamError(502, _NON_OBJECT_TOOL_ARGUMENTS)
    return parsed


def _response_text(response: dict[str, Any]) -> str:
    return _message_text(_first_choice(response))


def _get(source: Any, key: str) -> Any:
    return source.get(key) if isinstance(source, dict) else None


def _count(value: Any) -> int | None:
    return value if _is_int(value) else None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
