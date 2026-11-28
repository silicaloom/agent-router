"""Parse Anthropic Messages requests and encode their responses."""

from __future__ import annotations

from typing import Any

from ..adapters import CanonicalRequest
from ..errors import RequestValidationError


class AnthropicIngress:
    """The Anthropic Messages ingress adapter."""

    def parse(self, body: dict[str, Any]) -> CanonicalRequest:
        """Parse the Messages fields that routing and logging need.

        The original body is kept intact so the Anthropic-compatible upstream
        can forward system prompts, tools, and every other field unchanged.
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
        return CanonicalRequest(original=body, model=model, stream=stream)

    def encode_message(self, message: dict[str, Any]) -> dict[str, Any]:
        """Return the Anthropic-compatible body unchanged (R24)."""
        return message
