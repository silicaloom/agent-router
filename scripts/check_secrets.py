#!/usr/bin/env python3
"""Fail if a repository file contains a credential-shaped literal.

Samples use ``${ENV_VAR}`` references, ``CHANGE_ME``, or an EXAMPLE
placeholder. The scan covers every file that would be committed: it skips
version-control internals, build caches, and paths ``.gitignore`` excludes,
such as a developer's local ``.env`` or ``config.toml``.
"""

from __future__ import annotations

import re
import subprocess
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


def ignored(paths: list[Path]) -> set[Path]:
    """The paths ``.gitignore`` excludes, asked of git in one call.

    A work tree is the only place the question is meaningful: when git is
    missing, is run outside a repository, or fails, nothing is treated as
    ignored and the scan covers every file it can read.
    """
    if not paths:
        return set()
    try:
        result = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"],
            input="\0".join(str(path) for path in paths) + "\0",
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return set()
    if result.returncode not in (0, 1):
        return set()
    return {Path(name) for name in result.stdout.split("\0") if name}


def main(argv: list[str]) -> int:
    if argv:
        print("usage: check_secrets.py", file=sys.stderr)
        return 2
    candidates = [
        path
        for path in Path(".").rglob("*")
        if path.is_file()
        and not any(part in SKIPPED_DIRECTORIES for part in path.parts)
        and path.name not in SKIPPED_NAMES
    ]
    skipped = ignored(candidates)
    problems = []
    for path in candidates:
        if path not in skipped:
            problems += scan(path)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
