from __future__ import annotations

from pathlib import Path

import pytest

from agent_router import adapters, config


def provider(*protocols: str) -> config.Provider:
    return config.Provider(
        name="first",
        api_key="key",
        base_urls={name: f"https://{name}.example.com" for name in protocols},
    )


def loaded_config(tmp_path: Path, *protocols: str) -> config.Config:
    return config.Config(
        path=tmp_path / "config.toml",
        host="127.0.0.1",
        port=8787,
        providers={"first": provider(*protocols)},
        routes={
            "claude-sonnet-4-5": config.Route(
                pattern="claude-sonnet-4-5",
                provider="first",
                model="upstream-model",
            )
        },
        logging=config.LoggingConfig(
            level="info", path=tmp_path / "logs" / "agent-router.log"
        ),
    )


def test_register_and_get_an_ingress_adapter() -> None:
    adapter = object()
    adapters.register_ingress("test-ingress", adapter)  # type: ignore[arg-type]

    assert adapters.get_ingress("test-ingress") is adapter


def test_register_and_get_an_upstream_adapter() -> None:
    adapter = object()
    adapters.register_upstream("test-upstream", adapter)  # type: ignore[arg-type]

    assert adapters.get_upstream("test-upstream") is adapter


def test_registration_replaces_the_adapter_but_keeps_its_priority() -> None:
    first = object()
    later = object()
    replacement = object()
    adapters.register_upstream("test-priority", first)  # type: ignore[arg-type]
    adapters.register_upstream("test-later", later)  # type: ignore[arg-type]
    adapters.register_upstream("test-priority", replacement)  # type: ignore[arg-type]

    assert adapters.get_upstream("test-priority") is replacement
    assert (
        adapters.select_upstream(provider("test-priority", "test-later"))
        == "test-priority"
    )


def test_unknown_names_are_rejected() -> None:
    with pytest.raises(adapters.UnknownProtocol):
        adapters.get_ingress("missing")
    with pytest.raises(adapters.UnknownProtocol):
        adapters.get_upstream("missing")


def test_anthropic_compatible_endpoint_is_preferred() -> None:
    adapters.register_upstream("anthropic", object())  # type: ignore[arg-type]
    adapters.register_upstream("openai", object())  # type: ignore[arg-type]

    selected = adapters.select_upstream(provider("anthropic", "openai"))

    assert selected == "anthropic"


def test_an_openai_only_provider_selects_openai() -> None:
    adapters.register_upstream("anthropic", object())  # type: ignore[arg-type]
    adapters.register_upstream("openai", object())  # type: ignore[arg-type]

    selected = adapters.select_upstream(provider("openai"))

    assert selected == "openai"


def test_a_provider_with_only_a_later_protocol_selects_it() -> None:
    adapters.register_upstream("future", object())  # type: ignore[arg-type]

    selected = adapters.select_upstream(provider("future"))

    assert selected == "future"


def test_a_provider_without_an_endpoint_cannot_be_selected() -> None:
    with pytest.raises(ValueError):
        adapters.select_upstream(provider())


def test_known_protocols_pass_startup_validation(tmp_path: Path) -> None:
    adapters.register_upstream("anthropic", object())  # type: ignore[arg-type]
    adapters.register_upstream("openai", object())  # type: ignore[arg-type]

    adapters.validate_protocols(loaded_config(tmp_path, "anthropic", "openai"))


def test_an_unregistered_protocol_fails_startup_validation(tmp_path: Path) -> None:
    adapters.register_upstream("anthropic", object())  # type: ignore[arg-type]

    with pytest.raises(config.ConfigError) as error:
        adapters.validate_protocols(loaded_config(tmp_path, "custom"))

    message = str(error.value)
    assert "providers.first.custom_base_url" in message
    assert "unknown protocol" in message
