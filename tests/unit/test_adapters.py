from __future__ import annotations

import pytest

from agent_router import adapters, config


def provider(
    anthropic_base_url: str | None = None,
    openai_base_url: str | None = None,
) -> config.Provider:
    return config.Provider(
        name="first",
        api_key="key",
        anthropic_base_url=anthropic_base_url,
        openai_base_url=openai_base_url,
    )


def test_register_and_get_an_ingress_adapter() -> None:
    adapter = object()
    adapters.register_ingress("test-ingress", adapter)  # type: ignore[arg-type]

    assert adapters.get_ingress("test-ingress") is adapter


def test_register_and_get_an_upstream_adapter() -> None:
    adapter = object()
    adapters.register_upstream("test-upstream", adapter)  # type: ignore[arg-type]

    assert adapters.get_upstream("test-upstream") is adapter


def test_unknown_names_are_rejected() -> None:
    with pytest.raises(adapters.UnknownProtocol):
        adapters.get_ingress("missing")
    with pytest.raises(adapters.UnknownProtocol):
        adapters.get_upstream("missing")


def test_anthropic_compatible_endpoint_is_preferred() -> None:
    selected = adapters.select_upstream(
        provider(
            anthropic_base_url="https://first.example.com",
            openai_base_url="https://first.example.com/v1",
        )
    )

    assert selected == "anthropic"


def test_an_openai_only_provider_selects_openai() -> None:
    selected = adapters.select_upstream(
        provider(openai_base_url="https://first.example.com/v1")
    )

    assert selected == "openai"


def test_a_provider_without_an_endpoint_cannot_be_selected() -> None:
    with pytest.raises(ValueError):
        adapters.select_upstream(provider())
