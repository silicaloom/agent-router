"""Create, load, and compare the local access token."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Mapping
from pathlib import Path


class TokenError(Exception):
    """The token file cannot be loaded or is not private."""


def generate_token() -> str:
    """Return a new cryptographically secure local access token."""
    return secrets.token_urlsafe(32)


def load_token(path: Path) -> str:
    """Load the token at ``path``, refusing a group- or other-readable file."""
    if not path.is_file():
        raise TokenError(f"{path}: token file not found")
    try:
        mode = path.stat().st_mode
    except OSError:
        raise TokenError(f"{path}: token file cannot be read") from None
    if mode & 0o077:
        raise TokenError(
            f"{path}: token file is accessible to group or others;"
            f" run: chmod 600 {path}"
        )
    try:
        token = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise TokenError(f"{path}: token file cannot be read") from None
    if not token:
        raise TokenError(f"{path}: token file is empty")
    return token


def authorize(headers: Mapping[str, str], token: str) -> bool:
    """Whether a request carries the local token in either accepted header."""
    lowered = {name.lower(): value for name, value in headers.items()}

    authorization = lowered.get("authorization")
    if authorization is not None:
        parts = authorization.split(None, 1)
        if (
            len(parts) == 2
            and parts[0].lower() == "bearer"
            and _same(parts[1].strip(), token)
        ):
            return True

    api_key = lowered.get("x-api-key")
    return api_key is not None and _same(api_key.strip(), token)


def _same(candidate: str, token: str) -> bool:
    """Constant-time comparison that also accepts non-ASCII header values."""
    return hmac.compare_digest(candidate.encode("utf-8"), token.encode("utf-8"))
