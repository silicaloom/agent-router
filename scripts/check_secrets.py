#!/usr/bin/env python3
"""Fail if a repository file contains a credential-shaped literal.

Samples use ``${ENV_VAR}`` references, ``CHANGE_ME``, or an EXAMPLE
placeholder. The scan skips version-control internals and build caches.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SKIPPED_DIRECTORIES = {
    ".git",
    ".venv",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "build",
    "dist",
}
SKIPPED_NAMES = {"uv.lock", ".coverage"}
PLACEHOLDER_MARKERS = ("CHANGE_ME", "${", "[REDACTED]", "EXAMPLE", "placeholder")

PATTERNS = (
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"), "Anthropic-style API key"),
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}"), "OpenAI-style API key"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key"),
    (re.compile(r"ghp_[A-Za-z0-9]{20,}"), "GitHub token"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "Slack token"),
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "Google API key"),
    (
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
        "private key",
    ),
)


def scan(path: Path) -> list[str]:
    """Return one problem line per credential-shaped value in ``path``."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    problems = []
    for number, line in enumerate(text.splitlines(), start=1):
        if any(marker in line for marker in PLACEHOLDER_MARKERS):
            continue
        for pattern, label in PATTERNS:
            if pattern.search(line):
                problems.append(f"{path}:{number}: {label}")
                break
    return problems


def main(argv: list[str]) -> int:
    if argv:
        print("usage: check_secrets.py", file=sys.stderr)
        return 2
    problems = []
    for path in Path(".").rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIPPED_DIRECTORIES for part in path.parts):
            continue
        if path.name in SKIPPED_NAMES:
            continue
        problems += scan(path)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
