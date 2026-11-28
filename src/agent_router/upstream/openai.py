"""Send a canonical request to an OpenAI-compatible provider."""

from __future__ import annotations

from typing import Any

import httpx

from ..adapters import CanonicalRequest, UpstreamResult, Usage
from ..config import Provider
from ..errors import RequestValidationError, UpstreamError
from ..translation.openai import (
    estimate_input_tokens,
    response_usage,
    to_anthropic_response,
    to_openai_request,
)


class OpenAIUpstream:
    """The OpenAI-compatible upstream adapter for non-streaming text.

    The request is translated into a Chat Completions body and the response
    back into an Anthropic Message, so the service only ever sees the client's
    protocol. Token counts are estimated locally, without an upstream call.
    """

    async def send(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult:
        """POST the translated body to the provider's Chat Completions URL."""
        if request.stream:
            raise RequestValidationError(
                "stream: true is not supported on the OpenAI-compatible protocol"
            )

        url = provider.openai_chat_completions_url()
        payload = to_openai_request(request)
        headers = _headers(provider)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, json=payload, headers=headers)
                if response.is_success:
                    body = _decode_success(response, provider, url)
                else:
                    return UpstreamResult(
                        status=response.status_code,
                        body=_decode_error(response),
                    )
        except httpx.TimeoutException:
            raise UpstreamError(
                504, f"provider {provider.name} timed out at {url}"
            ) from None
        except httpx.HTTPError:
            raise UpstreamError(
                502, f"could not reach provider {provider.name} at {url}"
            ) from None

        usage = response_usage(body, request)
        message = to_anthropic_response(
            body,
            model=request.upstream_model or request.model,
            usage=usage,
        )
        return UpstreamResult(status=response.status_code, body=message, usage=usage)

    async def count_tokens(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult:
        """Answer from a local estimate; no request reaches the provider (R19)."""
        total = estimate_input_tokens(request)
        return UpstreamResult(
            status=200,
            body={"input_tokens": total},
            usage=Usage(input_tokens=total),
        )


def _headers(provider: Provider) -> dict[str, str]:
    """Only the provider's own credentials; no client token or protocol headers."""
    return {
        "content-type": "application/json",
        "authorization": f"Bearer {provider.api_key}",
    }


def _decode_success(
    response: httpx.Response, provider: Provider, url: str
) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        raise UpstreamError(
            502, f"provider {provider.name} returned invalid JSON at {url}"
        ) from None
    if not isinstance(body, dict):
        raise UpstreamError(
            502, f"provider {provider.name} returned a non-object JSON body at {url}"
        ) from None
    return body


def _decode_error(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
