"""Translate Anthropic Messages to OpenAI Chat Completions and back.

Text and tool calls are translated for the buffered path; the streaming path
translates text deltas only until the tool slices add streaming tool calls.
The module is pure; the upstream adapter owns the HTTP call.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import AsyncIterator
from typing import Any

from ..adapters import CanonicalRequest, SseEvent, Usage
from ..errors import RequestValidationError, UpstreamError

logger = logging.getLogger(__name__)

_UNSUPPORTED_BLOCKS = ("image", "document", "audio")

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
    sees the stream open immediately. The text block opens on the first
    non-empty fragment and closes before ``message_delta``, which carries the
    final usage that the request log records (R32, R33).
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

    text_open = False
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
        content = _get(choice.get("delta"), "content")
        if not isinstance(content, str) or not content:
            continue
        if not text_open:
            yield SseEvent(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            )
            text_open = True
        output_characters += len(content)
        yield SseEvent(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": content},
            },
        )

    if text_open:
        yield SseEvent("content_block_stop", {"type": "content_block_stop", "index": 0})
    if usage.input_tokens is None:
        usage.input_tokens = estimate_input_tokens(request)
        usage.estimated = True
    if usage.output_tokens is None:
        usage.output_tokens = _estimate(output_characters)
        usage.estimated = True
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
    if isinstance(choice, str):
        mapped = _TOOL_CHOICES.get(choice)
        if mapped is not None:
            payload["tool_choice"] = mapped
        return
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
        raise UpstreamError(
            502, "upstream returned a tool call with invalid JSON arguments"
        ) from None
    if not isinstance(parsed, dict):
        raise UpstreamError(
            502, "upstream returned a tool call whose arguments are not an object"
        )
    return parsed


def _response_text(response: dict[str, Any]) -> str:
    return _message_text(_first_choice(response))


def _get(source: Any, key: str) -> Any:
    return source.get(key) if isinstance(source, dict) else None


def _count(value: Any) -> int | None:
    return value if _is_int(value) else None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
