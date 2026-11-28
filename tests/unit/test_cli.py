from __future__ import annotations

import re
import stat
from pathlib import Path

import pytest

from agent_router import cli, config


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def test_version_prints_a_semantic_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])

    assert exit_info.value.code == 0
    output = capsys.readouterr().out.strip()
    assert re.search(r"\d+\.\d+\.\d+", output)


def test_an_unknown_command_exits_nonzero_with_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["bogus"])

    assert exit_info.value.code != 0
    assert "usage" in capsys.readouterr().err.lower()


def test_an_unknown_flag_exits_nonzero_with_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["init", "--bogus"])

    assert exit_info.value.code != 0
    assert "usage" in capsys.readouterr().err.lower()


def test_init_creates_private_files_and_next_steps(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = cli.main(["init"])

    assert result == 0
    root = home / ".agent-router"
    config_path = root / "config.toml"
    token_path = root / "token"
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert config_path.is_file()
    assert token_path.is_file()
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600

    sample = config_path.read_text()
    assert "anthropic_base_url" in sample
    assert "openai_base_url" in sample
    assert 'model = "example-anthropic-model"' in sample
    assert 'model = "example-openai-model"' in sample
    assert "${" in sample
    assert "sk-" not in sample
    assert token_path.read_text().strip()

    output = capsys.readouterr().out
    assert "Next" in output
    assert "agent-router serve" in output
    assert token_path.read_text().strip() not in output


def test_init_keeps_an_existing_config_and_token(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init"]) == 0
    config_path = home / ".agent-router" / "config.toml"
    token_path = home / ".agent-router" / "token"
    original_config = config_path.read_text()
    original_token = token_path.read_text()

    assert cli.main(["init"]) == 0

    assert config_path.read_text() == original_config
    assert token_path.read_text() == original_token
    assert "already exists" in capsys.readouterr().out


def test_init_force_replaces_the_config_but_keeps_the_token(home: Path) -> None:
    assert cli.main(["init"]) == 0
    config_path = home / ".agent-router" / "config.toml"
    token_path = home / ".agent-router" / "token"
    original_token = token_path.read_text()
    config_path.write_text("sentinel")

    assert cli.main(["init", "--force"]) == 0

    assert config_path.read_text() != "sentinel"
    assert "anthropic_base_url" in config_path.read_text()
    assert token_path.read_text() == original_token
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600


def test_init_sample_is_a_valid_config(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EXAMPLE_ANTHROPIC_API_KEY", "literal-one")
    monkeypatch.setenv("EXAMPLE_OPENAI_API_KEY", "literal-two")
    assert cli.main(["init"]) == 0

    loaded = config.load(home / ".agent-router" / "config.toml")

    assert loaded.providers["example-anthropic"].api_key == "literal-one"
    assert loaded.providers["example-openai"].api_key == "literal-two"
    assert loaded.routes["claude-sonnet-4-5"].model == "example-anthropic-model"
    assert loaded.routes["gpt-5"].model == "example-openai-model"


def test_serve_reports_a_config_error_and_exits_nonzero(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = home / "missing.toml"

    result = cli.main(["serve", "--config", str(missing)])

    assert result == 1
    error = capsys.readouterr().err
    assert str(missing) in error
    assert error.startswith("error:")
