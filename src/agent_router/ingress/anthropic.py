"""Parse Anthropic Messages requests and encode their responses."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..adapters import CanonicalRequest, SseEvent
from ..errors import RequestValidationError

_FORWARDED_HEADERS = ("anthropic-version", "anthropic-beta")


class AnthropicIngress:
    """The Anthropic Messages ingress adapter."""

    def parse(
        self, body: dict[str, Any], headers: Mapping[str, str]
    ) -> CanonicalRequest:
        """Parse the Messages fields that routing and logging need.

        The original body is kept intact so the Anthropic-compatible upstream
        can forward system prompts, tools, and every other field unchanged.
        The Anthropic protocol headers are the only client headers kept for the
        upstream; authentication and unrelated headers are never selected.
        """
        model = body.get("model")
        if not isinstance(model, str) or not model:
            raise RequestValidationError("messages: model must be a non-empty string")
        messages = body.get("messages")
        if not isinstance(messages, list):
            raise RequestValidationError("messages: messages must be an array")
        stream = body.get("stream", False)
        if not isinstance(stream, bool):
            raise RequestValidationError("messages: stream must be a boolean")

        lowered = {name.lower(): value for name, value in headers.items()}
        forwarded = {
            name: lowered[name] for name in _FORWARDED_HEADERS if name in lowered
        }
        return CanonicalRequest(
            original=body,
            model=model,
            stream=stream,
            headers=forwarded,
        )

    def encode_message(self, message: dict[str, Any]) -> dict[str, Any]:
        """Return the Anthropic-compatible body unchanged (R24)."""
        return message

    def encode_count_tokens(self, body: dict[str, Any]) -> dict[str, Any]:
        """Return the Anthropic-compatible token count unchanged."""
        return body

    def encode_stream(self, event: SseEvent) -> bytes:
        """Encode one event as an Anthropic SSE frame."""
        data = json.dumps(event.data, ensure_ascii=False, separators=(",", ":"))
        return f"event: {event.event}\ndata: {data}\n\n".encode()
