from __future__ import annotations

import pytest

from agent_router import config, routing


def provider(models: dict[str, str], name: str = "first") -> config.Provider:
    return config.Provider(
        name=name,
        api_key="key",
        base_urls={"anthropic": f"https://{name}.example.com"},
        models=models,
    )


def test_exact_match_wins_over_wildcard_and_default() -> None:
    active = provider(
        {
            "claude-sonnet-4-5": "exact-model",
            "claude-*": "wildcard-model",
            "default": "default-model",
        }
    )

    resolved = routing.resolve(active, "claude-sonnet-4-5")

    assert resolved.pattern == "claude-sonnet-4-5"
    assert resolved.model == "exact-model"


def test_wildcard_matches_a_prefix() -> None:
    active = provider({"claude-*": "wildcard-model"})

    resolved = routing.resolve(active, "claude-opus-4-6")

    assert resolved.pattern == "claude-*"
    assert resolved.model == "wildcard-model"


def test_the_longest_wildcard_wins() -> None:
    active = provider({"claude-*": "short-model", "claude-opus-*": "long-model"})

    resolved = routing.resolve(active, "claude-opus-4-6")

    assert resolved.pattern == "claude-opus-*"
    assert resolved.model == "long-model"


def test_default_is_the_fallback() -> None:
    active = provider({"claude-*": "claude-model", "default": "default-model"})

    resolved = routing.resolve(active, "gpt-5")

    assert resolved.pattern == "default"
    assert resolved.model == "default-model"


def test_an_exact_name_wins_over_default() -> None:
    active = provider({"gpt-5": "exact-model", "default": "default-model"})

    resolved = routing.resolve(active, "gpt-5")

    assert resolved.pattern == "gpt-5"
    assert resolved.model == "exact-model"


def test_a_miss_lists_the_active_provider_s_patterns() -> None:
    active = provider({"claude-*": "claude-model"})
    other = provider({"gpt-*": "gpt-model"}, name="second")

    with pytest.raises(routing.RouteNotFound) as error:
        routing.resolve(active, "gpt-5")

    message = str(error.value)
    assert "claude-*" in message
    assert "gpt-*" not in message
    assert other.name not in message
