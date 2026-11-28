# agent-router

A local API router that lets Claude Code use third-party providers exposing an
Anthropic-compatible or an OpenAI-compatible API. It is built with the
`nightshift` workflow. What it must do is in `docs/requirements.md`, how it is
built is in `docs/architecture.md` and, inside each module, in `docs/design/`,
and progress is in `docs/backlog.md`.

## Commands

- `make check`: formatting, lint, type checking, unit tests with the 85%
  coverage floor, the secret scan, and the document check. Run it after every
  change.
- `make e2e`: end-to-end tests that boot the router and mock upstreams on
  loopback with runtime-generated fake keys. Run it before a pull request.
- `uv run agent-router init`: create `~/.agent-router/` with a commented
  config and a local token.
- `uv run agent-router serve`: run the router on the configured loopback
  address.
- `uv run agent-router --version`: print the version.

## Rules

- Work on one slice at a time, with `/nightshift:build`. Tests come first.
- `.nightshift` holds the project's settings: `language`, `ci`, and
  `stop-after-slice`.
- The simplest design and code that meet the requirements. Nothing for a
  need that is not stated.
- Deep modules: small interfaces that hide substantial behavior.
- Tests go through public interfaces only and cover the core logic. None is
  redundant or written to raise coverage.
- Never commit to `main`. One branch and one squash-merged pull request per
  slice.
- Never print, echo, `cat`, or paste an API key, access token, or other secret
  into the session. Read a secret only inside a process that uses it, and mask
  it in every output; do not dump credential-bearing files or environment
  variables.
- Documents are in the `language` of `.nightshift`, except the words that
  scripts read: `Status:` lines with their values, `## Snn:`,
  `Acceptance criteria:`, `Notes:`, `Fixes:`, and `Closes:`. Code, comments, and
  commit messages are in English.
- Update the affected documents in the same change as the behavior.
- Do not edit `scripts/check-docs.py`; it is a copy from the plugin.
