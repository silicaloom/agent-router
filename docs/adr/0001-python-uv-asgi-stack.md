# 0001: Build on Python 3.12 with uv and an ASGI stack

## Context

agent-router must proxy streaming HTTP on macOS and Linux, run from source
with one command, translate two protocols, and stay testable enough for a
strict `make check`. There is no requirement for a single-file binary. The
realistic options were:

- **Go**: one static binary, low memory, but SSE parsing and JSON protocol
  mapping take more code, and the test tooling is less convenient for the
  protocol-heavy core.
- **Node/TypeScript**: `npx` distribution is natural and the Claude Code
  ecosystem is familiar, but streaming translation and config validation need
  more dependencies and build steps.
- **Python with uv**: mature async HTTP/SSE, `tomllib` in the standard library,
  simple packaging with `uv run`/`uv tool install`, and pytest-based unit tests
  for pure translation functions.

## Decision

Use Python 3.12 or newer, managed with `uv` from `pyproject.toml` and `uv.lock`.
Serve HTTP with Starlette and Uvicorn over ASGI, call upstreams with `httpx`,
and test with `pytest`, `pytest-asyncio`, and `coverage.py`. Static checks are
`ruff` and `mypy`. The package is `agent_router` with the console entry point
`agent-router`.

## Consequences

- Users need `uv` installed, or `uvx`/`uv tool install` for a one-command run.
  A future single-binary requirement would reopen this decision.
- The GIL is irrelevant because the work is I/O-bound; translation functions
  are pure Python and unit-testable without sockets.
- A future official or high-throughput protocol adapter can still be written in
  Python; if throughput ever becomes a requirement, it would need an ADR to
  move that adapter to another runtime.
