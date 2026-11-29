from __future__ import annotations

import re
import stat
from pathlib import Path

import pytest

from agent_router import cli, config


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("EXAMPLE_ANTHROPIC_API_KEY", "literal-one")
    monkeypatch.setenv("EXAMPLE_OPENAI_API_KEY", "literal-two")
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
    active_path = root / "active"
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert config_path.is_file()
    assert token_path.is_file()
    assert active_path.is_file()
    for path in (config_path, token_path, active_path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    sample = config_path.read_text()
    assert "anthropic_base_url" in sample
    assert "openai_base_url" in sample
    assert "[providers.example-anthropic.models]" in sample
    assert "[providers.example-openai.models]" in sample
    assert "example-anthropic-model" in sample
    assert "example-openai-model" in sample
    assert "${" in sample
    assert "[routes" not in sample
    assert "sk-" not in sample
    assert token_path.read_text().strip()
    assert active_path.read_text() == "example-anthropic\n"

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


def test_init_keeps_an_existing_active_provider(home: Path) -> None:
    root = home / ".agent-router"
    root.mkdir(parents=True)
    (root / "active").write_text("example-openai\n")

    assert cli.main(["init"]) == 0

    assert (root / "active").read_text() == "example-openai\n"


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


def test_init_sample_is_a_valid_config(home: Path) -> None:
    assert cli.main(["init"]) == 0

    loaded = config.load(home / ".agent-router" / "config.toml")

    assert loaded.providers["example-anthropic"].api_key == "literal-one"
    assert loaded.providers["example-openai"].api_key == "literal-two"
    assert loaded.providers["example-anthropic"].models == {
        "claude-sonnet-4-5": "example-anthropic-model"
    }
    assert loaded.providers["example-openai"].models == {
        "claude-*": "example-openai-model"
    }


def test_use_writes_the_named_provider(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init"]) == 0
    active_path = home / ".agent-router" / "active"

    result = cli.main(["use", "example-openai"])

    assert result == 0
    assert active_path.read_text() == "example-openai\n"
    assert stat.S_IMODE(active_path.stat().st_mode) == 0o600
    assert "example-openai" in capsys.readouterr().out


def test_use_rejects_an_unknown_name_and_leaves_the_file_unchanged(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init"]) == 0
    active_path = home / ".agent-router" / "active"
    original = active_path.read_text()

    result = cli.main(["use", "typo"])

    assert result != 0
    assert active_path.read_text() == original
    error = capsys.readouterr().err
    assert error.startswith("error:")
    assert "example-anthropic" in error
    assert "example-openai" in error


def test_use_without_a_name_reports_the_active_provider_and_protocols(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init"]) == 0
    active_path = home / ".agent-router" / "active"
    before = active_path.stat().st_mtime_ns

    result = cli.main(["use"])

    assert result == 0
    output = capsys.readouterr().out
    assert "active provider: example-anthropic" in output
    assert "example-anthropic: anthropic" in output
    assert "example-openai: openai" in output
    assert active_path.read_text() == "example-anthropic\n"
    assert active_path.stat().st_mtime_ns == before


def test_use_follows_the_config_path(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init"]) == 0
    source = home / ".agent-router" / "config.toml"
    other = tmp_path / "other"
    other.mkdir()
    target = other / "config.toml"
    target.write_text(source.read_text())
    target.chmod(0o600)

    result = cli.main(["use", "example-openai", "--config", str(target)])

    assert result == 0
    assert (other / "active").read_text() == "example-openai\n"
    assert (home / ".agent-router" / "active").read_text() == "example-anthropic\n"


def test_use_reports_a_config_error(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = home / "missing.toml"

    result = cli.main(["use", "first", "--config", str(missing)])

    assert result == 1
    error = capsys.readouterr().err
    assert error.startswith("error:")
    assert str(missing) in error


def test_serve_reports_a_config_error_and_exits_nonzero(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = home / "missing.toml"

    result = cli.main(["serve", "--config", str(missing)])

    assert result == 1
    error = capsys.readouterr().err
    assert str(missing) in error
    assert error.startswith("error:")


def test_serve_reports_a_missing_active_file(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init"]) == 0
    (home / ".agent-router" / "active").unlink()

    result = cli.main(["serve"])

    assert result == 1
    error = capsys.readouterr().err
    assert "active" in error
    assert "agent-router use" in error
