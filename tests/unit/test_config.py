from __future__ import annotations

import re
import textwrap
from pathlib import Path

import pytest

from agent_router import config


@pytest.fixture(autouse=True)
def first_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIRST_KEY", "resolved-key")


def write_config(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(text))
    path.chmod(mode)
    return path


BASE = """
    [server]
    host = "127.0.0.1"
    port = 8787

    [providers.first]
    api_key = "${FIRST_KEY}"
    anthropic_base_url = "https://first.example.com/v1/"

    [providers.first.models]
    "claude-sonnet-4-5" = "upstream-model"
    "claude-*" = "wildcard-model"

    [logging]
    level = "info"
"""

MODELS_TABLE = """
    [providers.first.models]
    "claude-sonnet-4-5" = "upstream-model"
    "claude-*" = "wildcard-model"
"""


def test_load_valid_config_expands_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIRST_KEY", "resolved-key")
    path = write_config(tmp_path, BASE)

    loaded = config.load(path)

    assert loaded.path == path
    assert loaded.host == "127.0.0.1"
    assert loaded.port == 8787
    assert loaded.providers["first"].api_key == "resolved-key"
    assert loaded.providers["first"].base_urls == {
        "anthropic": "https://first.example.com/v1"
    }
    assert loaded.providers["first"].models == {
        "claude-sonnet-4-5": "upstream-model",
        "claude-*": "wildcard-model",
    }
    assert loaded.logging.level == "info"
    assert loaded.logging.path == Path.home() / ".agent-router/logs/agent-router.log"


def test_a_provider_declares_each_protocol_by_its_base_url(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace(
            'anthropic_base_url = "https://first.example.com/v1/"',
            'anthropic_base_url = "https://first.example.com/v1/"\n'
            'openai_base_url = "https://first.example.com/openai/"',
        ),
    )

    loaded = config.load(path)

    assert loaded.providers["first"].base_urls == {
        "anthropic": "https://first.example.com/v1",
        "openai": "https://first.example.com/openai",
    }


def test_an_unregistered_protocol_field_still_parses(tmp_path: Path) -> None:
    path = write_config(tmp_path, BASE.replace("anthropic_base_url", "custom_base_url"))

    loaded = config.load(path)

    assert loaded.providers["first"].base_urls == {
        "custom": "https://first.example.com/v1"
    }


def test_literal_api_key_is_kept(tmp_path: Path) -> None:
    path = write_config(tmp_path, BASE.replace('"${FIRST_KEY}"', '"literal-key"'))

    loaded = config.load(path)

    assert loaded.providers["first"].api_key == "literal-key"


def test_missing_file_names_the_path(tmp_path: Path) -> None:
    path = tmp_path / "absent.toml"

    with pytest.raises(config.ConfigError, match=re.escape(str(path))):
        config.load(path)


def test_toml_error_names_the_path(tmp_path: Path) -> None:
    path = write_config(tmp_path, "this is not toml")

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert str(path) in str(error.value)


def test_type_error_names_the_field_without_the_value(tmp_path: Path) -> None:
    path = write_config(tmp_path, BASE.replace("port = 8787", 'port = "8787"'))

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert "server.port" in message
    assert "8787" not in message


def test_unknown_field_is_rejected(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace(
            'anthropic_base_url = "https://first.example.com/v1/"',
            'anthropic_base_url = "https://first.example.com/v1/"\nbogus = "x"',
        ),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "providers.first.bogus" in str(error.value)


def test_a_top_level_routes_table_is_rejected_as_an_unknown_field(
    tmp_path: Path,
) -> None:
    path = write_config(
        tmp_path,
        BASE.replace(
            "[logging]",
            '[routes."claude-sonnet-4-5"]\n'
            'provider = "first"\n'
            'model = "upstream-model"\n\n'
            "[logging]",
        ),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert ":routes:" in message
    assert "unknown field" in message


def test_a_provider_without_a_models_table_fails_at_startup(tmp_path: Path) -> None:
    path = write_config(tmp_path, BASE.replace(MODELS_TABLE, ""))

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "providers.first.models" in str(error.value)


def test_a_models_value_that_is_not_a_table_fails_at_startup(tmp_path: Path) -> None:
    path = write_config(
        tmp_path, BASE.replace(MODELS_TABLE, '    models = "claude-*"\n')
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "providers.first.models" in str(error.value)


def test_an_empty_models_table_fails_at_startup(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace(
            MODELS_TABLE,
            "\n[providers.first.models]\n",
        ),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "providers.first.models" in str(error.value)


def test_a_model_mapping_must_name_an_upstream_model(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace(
            '"claude-sonnet-4-5" = "upstream-model"', '"claude-sonnet-4-5" = ""'
        ),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "providers.first.models.claude-sonnet-4-5" in str(error.value)


def test_an_empty_model_pattern_is_rejected(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace('"claude-sonnet-4-5" = "upstream-model"', '"" = "upstream-model"'),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "providers.first.models" in str(error.value)


def test_a_bare_star_pattern_is_rejected_in_favour_of_default(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace('"claude-*" = "wildcard-model"', '"*" = "catch-all-model"'),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert "providers.first.models" in message
    assert "default" in message


def test_the_default_pattern_is_a_model_mapping(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace('"claude-*" = "wildcard-model"', 'default = "fallback-model"'),
    )

    loaded = config.load(path)

    assert loaded.providers["first"].models["default"] == "fallback-model"


def test_missing_environment_variable_names_only_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FIRST_KEY", raising=False)
    path = write_config(tmp_path, BASE)

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert "FIRST_KEY" in message
    assert "${" not in message


def test_malformed_environment_reference_is_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, BASE.replace('"${FIRST_KEY}"', '"$FIRST_KEY"'))

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert "providers.first.api_key" in message
    assert "$FIRST_KEY" not in message


def test_group_readable_config_is_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, BASE, mode=0o644)

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert str(path) in message
    assert f"chmod 600 {path}" in message


def test_non_loopback_host_is_rejected_without_echoing_the_value(
    tmp_path: Path,
) -> None:
    path = write_config(
        tmp_path, BASE.replace('host = "127.0.0.1"', 'host = "0.0.0.0"')
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert "server.host" in message
    assert "0.0.0.0" not in message


def test_provider_requires_an_endpoint(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace('anthropic_base_url = "https://first.example.com/v1/"', ""),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "providers.first" in str(error.value)
    assert "base_url" in str(error.value)


def test_provider_url_must_be_absolute_http(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace('"https://first.example.com/v1/"', '"first.example.com/v1"'),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert "providers.first.anthropic_base_url" in message
    assert "first.example.com/v1" not in message


def test_provider_url_rejects_userinfo_and_query(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        BASE.replace(
            '"https://first.example.com/v1/"',
            '"https://user:pass@first.example.com/v1?q=1"',
        ),
    )

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    message = str(error.value)
    assert "providers.first.anthropic_base_url" in message
    assert "pass" not in message


def test_logging_path_and_level_are_configurable(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "custom.log"
    path = write_config(
        tmp_path,
        BASE.replace('level = "info"', f'level = "debug"\npath = "{log_path}"'),
    )

    loaded = config.load(path)

    assert loaded.logging.level == "debug"
    assert loaded.logging.path == log_path


def test_unknown_logging_level_is_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, BASE.replace('level = "info"', 'level = "verbose"'))

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "logging.level" in str(error.value)


def test_host_defaults_to_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIRST_KEY", "resolved-key")
    path = write_config(tmp_path, BASE.replace('host = "127.0.0.1"\n', ""))

    loaded = config.load(path)

    assert loaded.host == "127.0.0.1"


def test_server_port_is_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIRST_KEY", "resolved-key")
    path = write_config(tmp_path, BASE.replace("port = 8787\n", ""))

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert "server.port" in str(error.value)


def test_timeout_and_body_limit_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIRST_KEY", "resolved-key")
    path = write_config(tmp_path, BASE)

    loaded = config.load(path)

    assert loaded.timeout_seconds == 120.0
    assert loaded.max_body_bytes == 32 * 1024 * 1024


def test_timeout_and_body_limit_are_configurable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIRST_KEY", "resolved-key")
    path = write_config(
        tmp_path,
        BASE.replace(
            "port = 8787",
            "port = 8787\ntimeout_seconds = 2.5\nmax_body_bytes = 1024",
        ),
    )

    loaded = config.load(path)

    assert loaded.timeout_seconds == 2.5
    assert loaded.max_body_bytes == 1024


@pytest.mark.parametrize(
    ("line", "field"),
    [
        ("timeout_seconds = 0", "server.timeout_seconds"),
        ("timeout_seconds = -1", "server.timeout_seconds"),
        ('timeout_seconds = "fast"', "server.timeout_seconds"),
        ("max_body_bytes = 0", "server.max_body_bytes"),
        ('max_body_bytes = "big"', "server.max_body_bytes"),
    ],
)
def test_invalid_limits_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, field: str
) -> None:
    monkeypatch.setenv("FIRST_KEY", "resolved-key")
    path = write_config(tmp_path, BASE.replace("port = 8787", f"port = 8787\n{line}"))

    with pytest.raises(config.ConfigError) as error:
        config.load(path)

    assert field in str(error.value)
