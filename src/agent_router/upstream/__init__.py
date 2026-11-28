"""Upstream protocol adapters and the error result they share."""

from __future__ import annotations

from typing import Any

import httpx

from ..adapters import UpstreamResult
from ..errors import upstream_message


def error_result(response: httpx.Response) -> UpstreamResult:
    """Decode a non-2xx response into a result carrying only its error message.

    A non-JSON or non-object body becomes an empty object. The decoded body
    stays on the result for the adapter contract, but the service only reads
    ``error_message`` from it, so no other field reaches the client or the log
    (R48).
    """
    body = _decode_error(response)
    return UpstreamResult(
        status=response.status_code,
        body=body,
        error_message=upstream_message(body),
    )


def _decode_error(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
