"""Anthropic error envelopes and upstream status mapping."""

from __future__ import annotations

from starlette.responses import JSONResponse

from .logging import redact


class RequestValidationError(Exception):
    """A client request cannot be parsed or is invalid."""


class RequestTooLarge(Exception):
    """A client request body exceeds the configured limit."""


class UpstreamError(Exception):
    """An upstream call failed before a response could be used."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def error_response(status: int, error_type: str, message: str) -> JSONResponse:
    """Build the Anthropic error envelope, with the message redacted."""
    return JSONResponse(
        {
            "type": "error",
            "error": {"type": error_type, "message": redact(message)},
        },
        status_code=status,
    )


def map_upstream(status: int) -> str:
    """Map an upstream HTTP status to an Anthropic error type."""
    if status == 400:
        return "invalid_request_error"
    if status == 401:
        return "authentication_error"
    if status == 403:
        return "permission_error"
    if status == 404:
        return "not_found_error"
    if status == 429:
        return "rate_limit_error"
    return "api_error"
