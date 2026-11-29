"""Resolve a client model name inside the active provider's model map."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Provider


class RouteNotFound(Exception):
    """No pattern in the provider's model map matches the request model."""


@dataclass(frozen=True)
class Route:
    """The matched model pattern and the upstream model it selects."""

    pattern: str
    model: str


def resolve(provider: Provider, model: str) -> Route:
    """Match ``model`` by exact pattern, then longest wildcard, then default."""
    exact = provider.models.get(model)
    if exact is not None:
        return Route(pattern=model, model=exact)

    wildcards = [
        (pattern, upstream)
        for pattern, upstream in provider.models.items()
        if pattern.endswith("*") and model.startswith(pattern[:-1])
    ]
    if wildcards:
        pattern, upstream = max(wildcards, key=lambda entry: len(entry[0]))
        return Route(pattern=pattern, model=upstream)

    default = provider.models.get("default")
    if default is not None:
        return Route(pattern="default", model=default)

    patterns = ", ".join(sorted(provider.models))
    raise RouteNotFound(
        f"active provider {provider.name} has no model pattern for {model!r};"
        f" configured patterns: {patterns}"
    )
