from __future__ import annotations

from pathlib import Path

import pytest

from agent_router import auth

TOKEN = "local-token-value"


def write_token(tmp_path: Path, text: str = TOKEN, mode: int = 0o600) -> Path:
    path = tmp_path / "token"
    path.write_text(text)
    path.chmod(mode)
    return path


def test_generated_tokens_are_long_and_distinct() -> None:
    first = auth.generate_token()
    second = auth.generate_token()

    assert len(first) >= 32
    assert first != second


def test_load_token_returns_the_stripped_value(tmp_path: Path) -> None:
    path = write_token(tmp_path, f"{TOKEN}\n")

    assert auth.load_token(path) == TOKEN


def test_missing_token_names_the_path(tmp_path: Path) -> None:
    path = tmp_path / "absent"

    with pytest.raises(auth.TokenError, match=str(path)):
        auth.load_token(path)


def test_group_readable_token_is_rejected(tmp_path: Path) -> None:
    path = write_token(tmp_path, TOKEN, mode=0o644)

    with pytest.raises(auth.TokenError) as error:
        auth.load_token(path)

    message = str(error.value)
    assert str(path) in message
    assert f"chmod 600 {path}" in message


def test_empty_token_is_rejected(tmp_path: Path) -> None:
    path = write_token(tmp_path, "  \n")

    with pytest.raises(auth.TokenError) as error:
        auth.load_token(path)

    assert str(path) in str(error.value)


def test_authorize_accepts_bearer_or_x_api_key() -> None:
    headers = {"authorization": f"Bearer {TOKEN}"}
    assert auth.authorize(headers, TOKEN)

    headers = {"X-API-Key": TOKEN}
    assert auth.authorize(headers, TOKEN)


def test_authorize_is_case_insensitive_for_the_header_and_scheme() -> None:
    headers = {"Authorization": f"bearer {TOKEN}"}
    assert auth.authorize(headers, TOKEN)


def test_authorize_rejects_a_missing_or_wrong_token() -> None:
    assert not auth.authorize({}, TOKEN)
    assert not auth.authorize({"authorization": "Bearer wrong"}, TOKEN)
    assert not auth.authorize({"x-api-key": "wrong"}, TOKEN)
    assert not auth.authorize({"authorization": "Basic abc"}, TOKEN)
    assert not auth.authorize({"x-api-key": "tökén"}, TOKEN)
    assert not auth.authorize({"authorization": "Bearer tökén"}, TOKEN)


def test_authorize_accepts_a_match_in_either_header() -> None:
    headers = {
        "authorization": "Bearer wrong",
        "x-api-key": TOKEN,
    }

    assert auth.authorize(headers, TOKEN)
