"""Resolve a client model name to a provider and upstream model."""

from __future__ import annotations

from .config import Config, Route


class RouteNotFound(Exception):
    """No configured route matches the request model."""


def resolve(config: Config, model: str) -> Route:
    """Select a route by exact match, then prefix wildcard, then ``default``."""
    exact = config.routes.get(model)
    if exact is not None:
        return exact

    wildcards = [
        route
        for pattern, route in config.routes.items()
        if pattern.endswith("*") and model.startswith(pattern[:-1])
    ]
    if wildcards:
        return max(wildcards, key=lambda route: len(route.pattern))

    default = config.routes.get("default")
    if default is not None:
        return default

    patterns = ", ".join(sorted(config.routes))
    raise RouteNotFound(f"configured model patterns: {patterns}")
