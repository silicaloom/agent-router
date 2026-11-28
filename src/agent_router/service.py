"""The ASGI application, request lifecycle, and authentication middleware."""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__, adapters, errors, routing
from .auth import authorize
from .config import Config
from .ingress.anthropic import AnthropicIngress
from .logging import RequestLog
from .upstream.anthropic import AnthropicUpstream

App = Starlette

INGRESS_PROTOCOL = "anthropic"
UPSTREAM_TIMEOUT = 120.0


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
            provider=None,
            protocol=None,
            status=401,
            duration_ms=_duration(started),
        )
        response = errors.error_response(
            401, "authentication_error", "missing or invalid access token"
        )
        await response(scope, receive, send)


def create_app(config: Config, token: str, logger: RequestLog) -> App:
    """Build the ASGI application for one validated configuration."""
    _register_builtins()

    async def health(request: Request) -> Response:
        started = time.perf_counter()
        response = JSONResponse(
            {
                "version": __version__,
                "listener": listener_url(config),
                "providers": sorted(config.providers),
            }
        )
        logger.record(
            request_id=str(uuid4()),
            model=None,
            provider=None,
            protocol=None,
            status=200,
            duration_ms=_duration(started),
        )
        return response

    async def messages(request: Request) -> Response:
        request_id = str(uuid4())
        started = time.perf_counter()
        fields: dict[str, Any] = {
            "request_id": request_id,
            "model": None,
            "provider": None,
            "protocol": None,
            "status": 500,
        }
        try:
            try:
                body: Any = await request.json()
            except ValueError:
                raise errors.RequestValidationError("invalid JSON body") from None
            if not isinstance(body, dict):
                raise errors.RequestValidationError(
                    "request body must be a JSON object"
                )

            ingress = adapters.get_ingress(INGRESS_PROTOCOL)
            canonical = ingress.parse(body, request.headers)
            fields["model"] = canonical.model

            try:
                route = routing.resolve(config, canonical.model)
            except routing.RouteNotFound as error:
                raise errors.RequestValidationError(str(error)) from None

            fields["provider"] = route.provider
            provider = config.providers[route.provider]
            protocol = adapters.select_upstream(provider)
            fields["protocol"] = protocol
            upstream = adapters.get_upstream(protocol)

            canonical = canonical.with_upstream_model(route.model)
            result = await upstream.send(canonical, provider, UPSTREAM_TIMEOUT)
            fields["status"] = result.status
            if result.status >= 400:
                return errors.error_response(
                    result.status,
                    errors.map_upstream(result.status),
                    f"upstream provider {provider.name} returned status"
                    f" {result.status}",
                )
            return JSONResponse(ingress.encode_message(result.body))
        except errors.RequestValidationError as error:
            fields["status"] = 400
            return errors.error_response(400, "invalid_request_error", str(error))
        except errors.UpstreamError as error:
            fields["status"] = error.status
            return errors.error_response(
                error.status, errors.map_upstream(error.status), error.message
            )
        except adapters.UnknownProtocol as error:
            fields["status"] = 500
            return errors.error_response(500, "api_error", str(error))
        except Exception:
            fields["status"] = 500
            return errors.error_response(500, "api_error", "internal server error")
        finally:
            fields["duration_ms"] = _duration(started)
            logger.record(**fields)

    async def http_error(request: Request, error: Exception) -> Response:
        started = time.perf_counter()
        assert isinstance(error, HTTPException)
        logger.record(
            request_id=str(uuid4()),
            model=None,
            provider=None,
            protocol=None,
            status=error.status_code,
            duration_ms=_duration(started),
        )
        error_type = (
            "not_found_error" if error.status_code == 404 else "invalid_request_error"
        )
        return errors.error_response(error.status_code, error_type, str(error.detail))

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/v1/messages", messages, methods=["POST"]),
        ],
        exception_handlers={HTTPException: http_error},
    )
    app.add_middleware(AuthMiddleware, token=token, logger=logger)
    return app


def _register_builtins() -> None:
    adapters.register_ingress(INGRESS_PROTOCOL, AnthropicIngress())
    adapters.register_upstream("anthropic", AnthropicUpstream())


def listener_url(config: Config) -> str:
    """The URL clients use for this configuration's loopback listener."""
    host = "[::1]" if config.host == "::1" else config.host
    return f"http://{host}:{config.port}"


def _duration(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)
