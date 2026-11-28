"""Send a canonical request to an OpenAI-compatible provider."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..adapters import (
    CanonicalRequest,
    SseEvent,
    UpstreamResult,
    UpstreamStream,
    Usage,
)
from ..config import Provider
from ..errors import UpstreamError, upstream_message
from ..translation.openai import (
    estimate_input_tokens,
    response_usage,
    to_anthropic_response,
    to_openai_request,
    translate_stream,
)


class OpenAIUpstream:
    """The OpenAI-compatible upstream adapter for text and tool calls.

    The request is translated into a Chat Completions body and the response,
    buffered or streamed, back into the client's protocol, so the service
    only ever sees the client's protocol. Token counts are estimated locally,
    without an upstream call.
    """

    async def send(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult | UpstreamStream:
        """POST the translated body to the provider's Chat Completions URL."""
        url = _chat_completions_url(provider)
        payload = to_openai_request(request)
        headers = _headers(provider)
        if request.stream:
            return await _post_stream(url, payload, headers, provider, timeout, request)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, json=payload, headers=headers)
                if not response.is_success:
                    return _error_result(response)
                body = _decode_success(response, provider, url)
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


async def _post_stream(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    provider: Provider,
    timeout: float,
    request: CanonicalRequest,
) -> UpstreamResult | UpstreamStream:
    """Open the upstream stream and return translated events without buffering."""
    client = httpx.AsyncClient(timeout=timeout)
    try:
        sent = client.build_request("POST", url, json=payload, headers=headers)
        response = await client.send(sent, stream=True)
    except httpx.TimeoutException:
        await client.aclose()
        raise UpstreamError(
            504, f"provider {provider.name} timed out at {url}"
        ) from None
    except httpx.HTTPError:
        await client.aclose()
        raise UpstreamError(
            502, f"could not reach provider {provider.name} at {url}"
        ) from None

    if not response.is_success:
        try:
            await response.aread()
            result = _error_result(response)
        except httpx.TimeoutException:
            raise UpstreamError(
                504, f"provider {provider.name} timed out at {url}"
            ) from None
        except httpx.HTTPError:
            raise UpstreamError(
                502, f"could not reach provider {provider.name} at {url}"
            ) from None
        finally:
            await response.aclose()
            await client.aclose()
        return result

    usage = Usage()
    chunks = _chunks(response, provider, url)
    return UpstreamStream(
        status=response.status_code,
        events=_translated_events(chunks, response, client, request, usage),
        usage=usage,
    )


async def _translated_events(
    chunks: AsyncIterator[dict[str, Any]],
    response: httpx.Response,
    client: httpx.AsyncClient,
    request: CanonicalRequest,
    usage: Usage,
) -> AsyncIterator[SseEvent]:
    """Translate the chunks and release the upstream stream when the consumer stops.

    The service closes this iterator, not the chunk iterator, so this wrapper
    owns the response and client. Closing a chunk iterator that was never
    started would not run its code, so the connection cannot be released from
    inside the chunk parser alone.
    """
    events = translate_stream(chunks, request, usage)
    try:
        async for event in events:
            yield event
    finally:
        await _aclose(events)
        await _aclose(chunks)
        await response.aclose()
        await client.aclose()


async def _aclose(iterator: AsyncIterator[Any]) -> None:
    close = getattr(iterator, "aclose", None)
    if close is not None:
        await close()


async def _chunks(
    response: httpx.Response,
    provider: Provider,
    url: str,
) -> AsyncIterator[dict[str, Any]]:
    """Decode the upstream's SSE data frames, ending at the ``[DONE]`` sentinel."""
    data_lines: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if data_lines:
                raw = "\n".join(data_lines)
                data_lines = []
                if raw.strip() == "[DONE]":
                    return
                yield _decode_chunk(raw, provider, url)
        elif line.startswith(":"):
            continue
        else:
            field, _, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "data":
                data_lines.append(value)


def _decode_chunk(raw: str, provider: Provider, url: str) -> dict[str, Any]:
    try:
        decoded: Any = json.loads(raw)
    except ValueError:
        raise UpstreamError(
            502, f"provider {provider.name} sent an invalid event at {url}"
        ) from None
    if not isinstance(decoded, dict):
        raise UpstreamError(
            502, f"provider {provider.name} sent an invalid event at {url}"
        ) from None
    return decoded


def _chat_completions_url(provider: Provider) -> str:
    """Build the Chat Completions URL from the provider's base URL.

    A base URL with its own path already carries the provider's version
    segment (``/v1``, ``/api/plan/v3``), so only the endpoint is appended.
    A bare origin gets the conventional ``/v1`` as well.
    """
    base = provider.base_url("openai")
    if urlsplit(base).path in ("", "/"):
        return f"{base}/v1/chat/completions"
    return f"{base}/chat/completions"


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


def _error_result(response: httpx.Response) -> UpstreamResult:
    """Keep only the decoded error body and its message; the rest is dropped."""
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
