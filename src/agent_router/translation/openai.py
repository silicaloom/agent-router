"""Translate Anthropic Messages to OpenAI Chat Completions and back.

Only the non-streaming text path lives here for now: streaming translation
arrives in a later slice. The module is pure; the upstream adapter owns the
HTTP call.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from ..adapters import CanonicalRequest, Usage
from ..errors import RequestValidationError

logger = logging.getLogger(__name__)

_UNSUPPORTED_BLOCKS = ("image", "document", "audio")

_STOP_REASONS = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "content_filter": "end_turn",
}


def to_openai_request(request: CanonicalRequest) -> dict[str, Any]:
    """Build the Chat Completions body for a canonical request.

    ``cache_control``, ``thinking``, ``metadata``, and the protocol headers
    never reach this body: the translation reads only the normalized text
    fields, so those Anthropic-only inputs cannot fail the request (R34).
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
    return payload


def to_anthropic_response(
    response: dict[str, Any], *, model: str, usage: Usage
) -> dict[str, Any]:
    """Build the Anthropic Message body from a non-streaming completion."""
    first = _first_choice(response)
    text = _message_text(first)
    finish_reason = first.get("finish_reason")
    if finish_reason == "content_filter":
        logger.warning("upstream finished with content_filter; using end_turn")
    stop_reason = (
        _STOP_REASONS.get(finish_reason, "end_turn")
        if isinstance(finish_reason, str)
        else "end_turn"
    )

    identity = response.get("id")
    content = [{"type": "text", "text": text}] if text else []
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
    source = response.get("usage")
    usage = Usage(
        input_tokens=_count(_get(source, "prompt_tokens")),
        output_tokens=_count(_get(source, "completion_tokens")),
    )
    if usage.input_tokens is None:
        usage.input_tokens = estimate_input_tokens(request)
        usage.estimated = True
    if usage.output_tokens is None:
        usage.output_tokens = _estimate(len(_response_text(response)))
        usage.estimated = True
    return usage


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
        if role not in ("user", "assistant"):
            continue
        text = _message_content(message.get("content"))
        if text:
            translated.append({"role": role, "content": text})
    return translated


def _message_content(content: Any) -> str:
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
        block_type = block.get("type")
        if block_type in _UNSUPPORTED_BLOCKS:
            raise RequestValidationError(
                f"content block type {block_type!r} is not supported"
                " on the OpenAI-compatible protocol"
            )
        if block_type == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
    return "\n\n".join(texts)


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


def _response_text(response: dict[str, Any]) -> str:
    return _message_text(_first_choice(response))


def _get(source: Any, key: str) -> Any:
    return source.get(key) if isinstance(source, dict) else None


def _count(value: Any) -> int | None:
    return value if _is_int(value) else None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
