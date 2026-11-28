from __future__ import annotations

import os
import secrets
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_router import auth

from .conftest import write_private


@dataclass
class Case:
    name: str
    text: str
    mode: int = 0o600
    token_mode: int = 0o600
    expected: str = ""


def valid_config(api_key: str, port: int) -> str:
    return f"""
[server]
host = "127.0.0.1"
port = {port}

[providers.first]
api_key = "{api_key}"
anthropic_base_url = "https://first.example.com"

[routes.claude-sonnet-4-5]
provider = "first"
model = "upstream-model"
"""


CASES = [
    Case("toml-error", "this is not toml", expected="invalid TOML"),
    Case(
        "type-error",
        valid_config("key", 8787).replace("port = 8787", 'port = "8787"'),
        expected="server.port",
    ),
    Case(
        "unknown-provider",
        valid_config("key", 8787).replace('provider = "first"', 'provider = "other"'),
        expected="routes.claude-sonnet-4-5.provider",
    ),
    Case(
        "missing-environment-variable",
        valid_config("${MISSING_TEST_KEY}", 8787),
        expected="MISSING_TEST_KEY",
    ),
    Case(
        "group-readable-config",
        valid_config("key", 8787),
        mode=0o644,
        expected="chmod 600",
    ),
    Case(
        "non-loopback-host",
        valid_config("key", 8787).replace('host = "127.0.0.1"', 'host = "0.0.0.0"'),
        expected="server.host",
    ),
    Case(
        "group-readable-token",
        valid_config("key", 8787),
        token_mode=0o644,
        expected="chmod 600",
    ),
    Case(
        "unknown-protocol",
        valid_config("key", 8787).replace("anthropic_base_url", "custom_base_url"),
        expected="providers.first.custom_base_url",
    ),
]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path


@pytest.mark.parametrize("case", CASES, ids=[case.name for case in CASES])
def test_serve_rejects_invalid_configuration(case: Case, home: Path) -> None:
    secret_value = "provider-value-" + secrets.token_urlsafe(8)
    root = home / ".agent-router"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    config_path = write_private(
        root / "config.toml",
        case.text.replace('"key"', f'"{secret_value}"'),
    )
    config_path.chmod(case.mode)
    token_path = write_private(root / "token", f"{auth.generate_token()}\n")
    token_path.chmod(case.token_mode)
    environment = {**os.environ, "HOME": str(home)}

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_router",
            "serve",
            "--config",
            str(config_path),
        ],
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )

    relevant_path = token_path if case.name == "group-readable-token" else config_path
    assert result.returncode != 0
    assert str(relevant_path) in result.stderr
    assert case.expected in result.stderr
    assert secret_value not in result.stderr


def test_serve_rejects_a_missing_config(home: Path) -> None:
    missing = home / "missing.toml"
    environment = {**os.environ, "HOME": str(home)}

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_router",
            "serve",
            "--config",
            str(missing),
        ],
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )

    assert result.returncode != 0
    assert str(missing) in result.stderr
