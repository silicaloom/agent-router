"""Forward a canonical request to an Anthropic-compatible provider."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..adapters import CanonicalRequest, SseEvent, UpstreamResult, UpstreamStream, Usage
from ..config import Provider
from ..errors import UpstreamError, upstream_message


class AnthropicUpstream:
    """The Anthropic-compatible upstream adapter.

    The body is forwarded unchanged apart from the route's upstream model;
    a streaming body is parsed into events and re-encoded by the ingress, and
    usage is collected from the stream so the log can record it.
    """

    async def send(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult | UpstreamStream:
        """POST the original body to the provider's Messages endpoint.

        The client's authorization and cookies are never forwarded: only the
        provider's ``x-api-key`` authenticates the upstream call. The ingress
        adapter's selected protocol headers (``anthropic-version`` and
        ``anthropic-beta``) are kept.
        """
        url = _url(provider, "/messages")
        payload = _payload(request)
        headers = _headers(request, provider)
        if request.stream:
            return await _post_stream(url, payload, headers, provider, timeout)
        return await _post_json(url, payload, headers, provider, timeout)

    async def count_tokens(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult:
        """POST the original body to the provider's token-count endpoint."""
        url = _url(provider, "/messages/count_tokens")
        result = await _post_json(
            url,
            _payload(request),
            _headers(request, provider),
            provider,
            timeout,
        )
        if result.status >= 400:
            return result
        total = result.body.get("input_tokens")
        usage = Usage(
            input_tokens=total
            if isinstance(total, int) and not isinstance(total, bool)
            else None
        )
        return UpstreamResult(status=result.status, body=result.body, usage=usage)


def _url(provider: Provider, suffix: str) -> str:
    """Build a Messages URL without duplicating a ``/v1`` already in the base."""
    base = provider.base_url("anthropic")
    if base.endswith("/v1"):
        return f"{base}{suffix}"
    return f"{base}/v1{suffix}"


def _payload(request: CanonicalRequest) -> dict[str, Any]:
    payload = dict(request.original)
    if request.upstream_model is not None:
        payload["model"] = request.upstream_model
    return payload


def _headers(request: CanonicalRequest, provider: Provider) -> dict[str, str]:
    headers = {
        "content-type": "application/json",
        "x-api-key": provider.api_key,
    }
    headers.update(request.headers)
    return headers


async def _post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    provider: Provider,
    timeout: float,
) -> UpstreamResult:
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
    return UpstreamResult(
        status=response.status_code, body=body, usage=_message_usage(body)
    )


async def _post_stream(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    provider: Provider,
    timeout: float,
) -> UpstreamResult | UpstreamStream:
    client = httpx.AsyncClient(timeout=timeout)
    try:
        request = client.build_request("POST", url, json=payload, headers=headers)
        response = await client.send(request, stream=True)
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
    return UpstreamStream(
        status=response.status_code,
        events=_sse_events(response, client, usage, provider, url),
        usage=usage,
    )


async def _sse_events(
    response: httpx.Response,
    client: httpx.AsyncClient,
    usage: Usage,
    provider: Provider,
    url: str,
) -> AsyncIterator[SseEvent]:
    """Parse the upstream's SSE frames, closing the connection at the end."""
    name: str | None = None
    data_lines: list[str] = []
    try:
        async for line in response.aiter_lines():
            if line == "":
                if name is not None or data_lines:
                    yield _sse_event(name, data_lines, provider, url, usage)
                name = None
                data_lines = []
            elif line.startswith(":"):
                continue
            else:
                field, _, value = line.partition(":")
                value = value[1:] if value.startswith(" ") else value
                if field == "event":
                    name = value
                elif field == "data":
                    data_lines.append(value)
    finally:
        await response.aclose()
        await client.aclose()


def _sse_event(
    name: str | None,
    data_lines: list[str],
    provider: Provider,
    url: str,
    usage: Usage,
) -> SseEvent:
    event = name or "message"
    raw = "\n".join(data_lines)
    if not raw:
        data: dict[str, Any] = {}
    else:
        try:
            decoded: Any = json.loads(raw)
        except ValueError:
            raise UpstreamError(
                502, f"provider {provider.name} sent an invalid event at {url}"
            ) from None
        if not isinstance(decoded, dict):
            raise UpstreamError(
                502, f"provider {provider.name} sent an invalid event at {url}"
            )
        data = decoded
    _record_usage(usage, event, data)
    return SseEvent(event=event, data=data)


def _record_usage(usage: Usage, event: str, data: dict[str, Any]) -> None:
    source: Any = None
    if event == "message_start":
        message = data.get("message")
        if isinstance(message, dict):
            source = message.get("usage")
    elif event == "message_delta":
        source = data.get("usage")
    if isinstance(source, dict):
        _apply_usage(usage, source)


def _apply_usage(usage: Usage, source: dict[str, Any]) -> None:
    input_tokens = source.get("input_tokens")
    if isinstance(input_tokens, int) and not isinstance(input_tokens, bool):
        usage.input_tokens = input_tokens
    output_tokens = source.get("output_tokens")
    if isinstance(output_tokens, int) and not isinstance(output_tokens, bool):
        usage.output_tokens = output_tokens


def _message_usage(body: dict[str, Any]) -> Usage:
    usage = Usage()
    source = body.get("usage")
    if isinstance(source, dict):
        _apply_usage(usage, source)
    return usage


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
