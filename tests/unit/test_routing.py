from __future__ import annotations

from pathlib import Path

import pytest

from agent_router import config, routing


def make_config(routes: dict[str, config.Route]) -> config.Config:
    return config.Config(
        path=Path("config.toml"),
        host="127.0.0.1",
        port=8787,
        providers={},
        routes=routes,
        logging=config.LoggingConfig(level="info", path=Path("agent-router.log")),
    )


def route(
    pattern: str, provider: str = "first", model: str = "upstream-model"
) -> config.Route:
    return config.Route(pattern=pattern, provider=provider, model=model)


def test_exact_match_wins_over_wildcard_and_default() -> None:
    loaded = make_config(
        {
            "claude-sonnet-4-5": route("claude-sonnet-4-5", model="exact-model"),
            "claude-*": route("claude-*", model="wildcard-model"),
            "default": route("default", model="default-model"),
        }
    )

    resolved = routing.resolve(loaded, "claude-sonnet-4-5")

    assert resolved.model == "exact-model"
    assert resolved.provider == "first"


def test_wildcard_matches_a_prefix() -> None:
    loaded = make_config({"claude-*": route("claude-*", model="wildcard-model")})

    resolved = routing.resolve(loaded, "claude-opus-4-6")

    assert resolved.model == "wildcard-model"


def test_the_longest_wildcard_wins() -> None:
    loaded = make_config(
        {
            "claude-*": route("claude-*", model="short-model"),
            "claude-opus-*": route("claude-opus-*", model="long-model"),
        }
    )

    resolved = routing.resolve(loaded, "claude-opus-4-6")

    assert resolved.model == "long-model"


def test_default_is_the_fallback() -> None:
    loaded = make_config(
        {
            "claude-*": route("claude-*", model="claude-model"),
            "default": route("default", model="default-model"),
        }
    )

    resolved = routing.resolve(loaded, "gpt-5")

    assert resolved.model == "default-model"


def test_a_miss_lists_the_configured_patterns() -> None:
    loaded = make_config({"claude-*": route("claude-*", model="claude-model")})

    with pytest.raises(routing.RouteNotFound) as error:
        routing.resolve(loaded, "gpt-5")

    assert "claude-*" in str(error.value)
