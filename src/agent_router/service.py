"""The ASGI application, request lifecycle, and authentication middleware."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__, adapters, errors, routing, selection
from .adapters import IngressAdapter, SseEvent, UpstreamResult, UpstreamStream, Usage
from .auth import authorize
from .config import Config
from .ingress.anthropic import AnthropicIngress
from .logging import RequestLog, redact
from .upstream.anthropic import AnthropicUpstream
from .upstream.openai import OpenAIUpstream

App = Starlette

INGRESS_PROTOCOL = "anthropic"
MESSAGES_OPERATION = "messages"
COUNT_TOKENS_OPERATION = "count_tokens"
UPSTREAM_MESSAGE_LIMIT = 500


class AuthMiddleware:
    """Require the local token on every ``/v1/`` request before parsing."""

    def __init__(self, app: ASGIApp, token: str, logger: RequestLog) -> None:
        self.app = app
        self.token = token
        self.logger = logger

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            await self.app(scope, receive, send)
            return

        if authorize(Headers(scope=scope), self.token):
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        self.logger.record(
            request_id=str(uuid4()),
            model=None,
            route=None,
            provider=None,
            protocol=None,
            upstream_model=None,
            status=401,
            stream=None,
            input_tokens=None,
            output_tokens=None,
            usage_estimated=False,
            error="authentication_error",
            upstream_message=None,
            duration_ms=_duration(started),
        )
        response = errors.error_response(
            401, "authentication_error", "missing or invalid access token"
        )
        await response(scope, receive, send)


def create_app(config: Config, token: str, logger: RequestLog) -> App:
    """Build the ASGI application for one validated configuration.

    The startup check of the ``active`` file happens here, before the caller
    binds a listener, so a missing or empty file stops ``serve`` rather than
    the first request (R51).
    """
    _register_builtins()
    adapters.validate_protocols(config)
    selector = selection.Selector(config, selection.path_for(config), logger)
    selector.current()

    async def health(request: Request) -> Response:
        started = time.perf_counter()
        response = JSONResponse(
            {
                "version": __version__,
                "listener": listener_url(config),
                "providers": sorted(config.providers),
                "active": selector.current(),
            }
        )
        logger.record(
            request_id=str(uuid4()),
            model=None,
            route=None,
            provider=None,
            protocol=None,
            upstream_model=None,
            status=200,
            stream=None,
            input_tokens=None,
            output_tokens=None,
            usage_estimated=False,
            error=None,
            upstream_message=None,
            duration_ms=_duration(started),
        )
        return response

    async def proxy(request: Request, operation: str) -> Response:
        request_id = str(uuid4())
        started = time.perf_counter()
        fields: dict[str, Any] = {
            "request_id": request_id,
            "model": None,
            "route": None,
            "provider": None,
            "protocol": None,
            "upstream_model": None,
            "status": 500,
            "stream": None,
            "input_tokens": None,
            "output_tokens": None,
            "usage_estimated": False,
            "error": None,
            "upstream_message": None,
        }
        streaming = False
        try:
            body = await _read_json(request, config.max_body_bytes)
            if not isinstance(body, dict):
                raise errors.RequestValidationError(
                    "request body must be a JSON object"
                )

            ingress = adapters.get_ingress(INGRESS_PROTOCOL)
            canonical = ingress.parse(body, request.headers)
            fields["model"] = canonical.model
            fields["stream"] = canonical.stream

            provider = config.providers[selector.current()]
            try:
                route = routing.resolve(provider, canonical.model)
            except routing.RouteNotFound as error:
                raise errors.RequestValidationError(str(error)) from None

            fields["route"] = route.pattern
            fields["provider"] = provider.name
            fields["upstream_model"] = route.model
            protocol = adapters.select_upstream(provider)
            fields["protocol"] = protocol
            upstream = adapters.get_upstream(protocol)

            canonical = canonical.with_upstream_model(route.model)
            result: UpstreamResult | UpstreamStream
            if operation == COUNT_TOKENS_OPERATION:
                result = await upstream.count_tokens(
                    canonical, provider, config.timeout_seconds
                )
            else:
                result = await upstream.send(
                    canonical, provider, config.timeout_seconds
                )
            fields["status"] = result.status
            if isinstance(result, UpstreamResult) and result.status >= 400:
                error_type = errors.map_upstream(result.status)
                fields["error"] = error_type
                detail = _upstream_detail(result.error_message)
                fields["upstream_message"] = detail
                message = (
                    f"upstream provider {provider.name} returned status {result.status}"
                )
                if detail is not None:
                    message = f"{message}: {detail}"
                return errors.error_response(result.status, error_type, message)
            fields["input_tokens"] = result.usage.input_tokens
            fields["output_tokens"] = result.usage.output_tokens
            fields["usage_estimated"] = result.usage.estimated

            if isinstance(result, UpstreamStream):
                streaming = True
                return StreamResponse(
                    _encode_events(ingress, result, fields),
                    events=result.events,
                    usage=result.usage,
                    fields=fields,
                    started=started,
                    logger=logger,
                )
            if operation == COUNT_TOKENS_OPERATION:
                return JSONResponse(ingress.encode_count_tokens(result.body))
            return JSONResponse(ingress.encode_message(result.body))
        except errors.RequestTooLarge:
            fields["status"] = 413
            fields["error"] = "invalid_request_error"
            return errors.error_response(
                413, "invalid_request_error", "request body is too large"
            )
        except errors.RequestValidationError as error:
            fields["status"] = 400
            fields["error"] = "invalid_request_error"
            return errors.error_response(400, "invalid_request_error", str(error))
        except errors.UpstreamError as error:
            fields["status"] = error.status
            fields["error"] = errors.map_upstream(error.status)
            return errors.error_response(
                error.status, errors.map_upstream(error.status), error.message
            )
        except adapters.UnknownProtocol as error:
            fields["status"] = 500
            fields["error"] = "api_error"
            return errors.error_response(500, "api_error", str(error))
        except Exception:
            fields["status"] = 500
            fields["error"] = "api_error"
            return errors.error_response(500, "api_error", "internal server error")
        finally:
            if not streaming:
                fields["duration_ms"] = _duration(started)
                logger.record(**fields)

    async def messages(request: Request) -> Response:
        return await proxy(request, MESSAGES_OPERATION)

    async def count_tokens(request: Request) -> Response:
        return await proxy(request, COUNT_TOKENS_OPERATION)

    async def http_error(request: Request, error: Exception) -> Response:
        started = time.perf_counter()
        assert isinstance(error, HTTPException)
        error_type = (
            "not_found_error" if error.status_code == 404 else "invalid_request_error"
        )
        logger.record(
            request_id=str(uuid4()),
            model=None,
            route=None,
            provider=None,
            protocol=None,
            upstream_model=None,
            status=error.status_code,
            stream=None,
            input_tokens=None,
            output_tokens=None,
            usage_estimated=False,
            error=error_type,
            upstream_message=None,
            duration_ms=_duration(started),
        )
        return errors.error_response(error.status_code, error_type, str(error.detail))

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/v1/messages/count_tokens", count_tokens, methods=["POST"]),
        ],
        exception_handlers={HTTPException: http_error},
    )
    app.add_middleware(AuthMiddleware, token=token, logger=logger)
    # ``serve`` reports the startup provider from the same selector the
    # requests use, so the printed line and the first request agree.
    app.state.selector = selector
    return app


class StreamResponse(StreamingResponse):
    """A stream that writes the request's one log record when it ends.

    The handler returns before any event is sent, so it cannot log a streamed
    request itself. This response owns the record instead: it runs after the
    last event and after a client disconnect, closes the upstream event
    iterator either way, and reads the usage the producer accumulated.
    """

    def __init__(
        self,
        content: AsyncIterator[bytes],
        *,
        events: AsyncIterator[SseEvent],
        usage: Usage,
        fields: dict[str, Any],
        started: float,
        logger: RequestLog,
    ) -> None:
        super().__init__(content, media_type="text/event-stream")
        self._events = events
        self._usage = usage
        self._fields = fields
        self._started = started
        self._logger = logger

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await _aclose(self._events)
            self._fields["input_tokens"] = self._usage.input_tokens
            self._fields["output_tokens"] = self._usage.output_tokens
            self._fields["usage_estimated"] = self._usage.estimated
            self._fields["duration_ms"] = _duration(self._started)
            self._logger.record(**self._fields)


async def _aclose(iterator: AsyncIterator[Any]) -> None:
    close = getattr(iterator, "aclose", None)
    if close is not None:
        await close()


async def _read_json(request: Request, limit: int) -> Any:
    """Read at most ``limit`` bytes and decode the JSON body."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise errors.RequestValidationError(
                "invalid Content-Length header"
            ) from None
        if length < 0:
            raise errors.RequestValidationError("invalid Content-Length header")
        if length > limit:
            raise errors.RequestTooLarge

    received = bytearray()
    async for chunk in request.stream():
        received.extend(chunk)
        if len(received) > limit:
            raise errors.RequestTooLarge

    try:
        return json.loads(bytes(received))
    except ValueError:
        raise errors.RequestValidationError("invalid JSON body") from None


async def _encode_events(
    ingress: IngressAdapter,
    result: UpstreamStream,
    fields: dict[str, Any],
) -> AsyncIterator[bytes]:
    """Encode each upstream event as SSE.

    A failure after the status was sent cannot be remapped; it is recorded as
    the ``api_error`` category by ``StreamResponse`` when the response ends.
    """
    try:
        async for event in result.events:
            yield ingress.encode_stream(event)
    except Exception:
        fields["error"] = "api_error"
        raise


def _register_builtins() -> None:
    adapters.register_ingress(INGRESS_PROTOCOL, AnthropicIngress())
    adapters.register_upstream("anthropic", AnthropicUpstream())
    adapters.register_upstream("openai", OpenAIUpstream())


def listener_url(config: Config) -> str:
    """The URL clients use for this configuration's loopback listener."""
    host = "[::1]" if config.host == "::1" else config.host
    return f"http://{host}:{config.port}"


def _upstream_detail(message: str | None) -> str | None:
    """Redact the upstream message and cap it at 500 characters (R48)."""
    if message is None:
        return None
    return redact(message)[:UPSTREAM_MESSAGE_LIMIT]


def _duration(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
