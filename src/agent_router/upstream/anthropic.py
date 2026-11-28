"""Forward a canonical request to an Anthropic-compatible provider."""

from __future__ import annotations

from typing import Any

import httpx

from ..adapters import CanonicalRequest, UpstreamResult
from ..config import Provider
from ..errors import UpstreamError


class AnthropicUpstream:
    """The Anthropic-compatible upstream adapter."""

    async def send(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult:
        """POST the original body to the provider's Messages endpoint.

        The client's authorization and cookies are never forwarded: only the
        provider's ``x-api-key`` authenticates the upstream call. The ingress
        adapter's selected protocol headers (``anthropic-version`` and
        ``anthropic-beta``) are kept.
        """
        url = provider.anthropic_messages_url()
        payload = dict(request.original)
        if request.upstream_model is not None:
            payload["model"] = request.upstream_model
        headers = {
            "content-type": "application/json",
            "x-api-key": provider.api_key,
        }
        headers.update(request.headers)

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException:
            raise UpstreamError(
                504, f"provider {provider.name} timed out at {url}"
            ) from None
        except httpx.HTTPError:
            raise UpstreamError(
                502, f"could not reach provider {provider.name} at {url}"
            ) from None

        body = _decode_body(response, provider, url)
        return UpstreamResult(status=response.status_code, body=body)


def _decode_body(
    response: httpx.Response, provider: Provider, url: str
) -> dict[str, Any]:
    if not response.is_success:
        try:
            body = response.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}
    try:
        body = response.json()
    except ValueError:
        raise UpstreamError(
            502, f"provider {provider.name} returned invalid JSON at {url}"
        ) from None
    if not isinstance(body, dict):
        raise UpstreamError(
            502, f"provider {provider.name} returned a non-object JSON body at {url}"
        )
    return body
