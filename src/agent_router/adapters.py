"""The canonical request model and the protocol adapter registry."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from .config import Provider


class UnknownProtocol(Exception):
    """No adapter is registered for a protocol name."""


@dataclass(frozen=True)
class CanonicalRequest:
    """The ingress request before protocol selection.

    ``original`` keeps the ingress JSON for pass-through protocols; the
    normalized fields drive translation. ``upstream_model`` is filled after
    routing, because a route names the provider's model explicitly.
    """

    original: dict[str, Any]
    model: str
    stream: bool = False
    upstream_model: str | None = None
    headers: dict[str, str] = field(default_factory=dict)

    def with_upstream_model(self, model: str) -> CanonicalRequest:
        """Return a copy that sends ``model`` to the provider."""
        return replace(self, upstream_model=model)


@dataclass
class Usage:
    """Token counts the log records, and the estimate flag.

    The upstream adapter fills this even while a stream is being consumed, so
    the service reads the final counts after the stream ends.
    """

    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated: bool = False


@dataclass(frozen=True)
class SseEvent:
    """One server-sent event in the client's event vocabulary."""

    event: str
    data: dict[str, Any]


@dataclass(frozen=True)
class UpstreamResult:
    """A decoded upstream response, before the ingress encodes it."""

    status: int
    body: dict[str, Any]
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class UpstreamStream:
    """A successful streaming upstream response.

    ``events`` are decoded into the client event vocabulary by the upstream
    adapter; the ingress encodes them as SSE. ``usage`` is updated by the
    producer as ``events`` is consumed.
    """

    status: int
    events: AsyncIterator[SseEvent]
    usage: Usage = field(default_factory=Usage)


class IngressAdapter(Protocol):
    """Parse a client request and encode a response in the client protocol."""

    def parse(
        self, body: dict[str, Any], headers: Mapping[str, str]
    ) -> CanonicalRequest:
        """Parse a decoded request body and its protocol headers."""

    def encode_message(self, message: dict[str, Any]) -> dict[str, Any]:
        """Encode a non-streaming response."""

    def encode_count_tokens(self, body: dict[str, Any]) -> dict[str, Any]:
        """Encode a token-count response."""

    def encode_stream(self, event: SseEvent) -> bytes:
        """Encode one stream event as the client's wire format."""


class UpstreamAdapter(Protocol):
    """Send a canonical request to one provider protocol."""

    async def send(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult | UpstreamStream:
        """Return the decoded upstream response."""

    async def count_tokens(
        self, request: CanonicalRequest, provider: Provider, timeout: float
    ) -> UpstreamResult:
        """Return the upstream token count for ``request``."""


_INGRESS: dict[str, IngressAdapter] = {}
_UPSTREAM: dict[str, UpstreamAdapter] = {}


def register_ingress(name: str, adapter: IngressAdapter) -> None:
    """Register an ingress adapter under a protocol name."""
    _INGRESS[name] = adapter


def register_upstream(name: str, adapter: UpstreamAdapter) -> None:
    """Register an upstream adapter under a protocol name."""
    _UPSTREAM[name] = adapter


def get_ingress(name: str) -> IngressAdapter:
    """Return the registered ingress adapter for ``name``."""
    try:
        return _INGRESS[name]
    except KeyError:
        raise UnknownProtocol(f"no ingress adapter registered for {name!r}") from None


def get_upstream(name: str) -> UpstreamAdapter:
    """Return the registered upstream adapter for ``name``."""
    try:
        return _UPSTREAM[name]
    except KeyError:
        raise UnknownProtocol(f"no upstream adapter registered for {name!r}") from None


def select_upstream(provider: Provider) -> str:
    """Return the preferred upstream protocol for ``provider``.

    An Anthropic-compatible endpoint is preferred when a provider exposes
    both, because it needs no translation.
    """
    if provider.anthropic_base_url is not None:
        return "anthropic"
    if provider.openai_base_url is not None:
        return "openai"
    raise ValueError(f"provider {provider.name} declares no upstream protocol")
