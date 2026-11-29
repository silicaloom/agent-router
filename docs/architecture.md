# Architecture

Status: Approved

How agent-router is built. What it must do is in
[requirements.md](requirements.md). Reasons for the decisions that are costly
to reverse are in [ADR 0001](adr/0001-python-uv-asgi-stack.md),
[ADR 0002](adr/0002-pluggable-protocol-adapters.md),
[ADR 0003](adr/0003-toml-config-schema.md), and
[ADR 0004](adr/0004-active-provider-file.md). This document holds what spans
modules; the decisions inside one module are in `docs/design/<module>.md`.

## Overview

agent-router is a local ASGI service wrapped by a CLI. `agent-router init`
writes a 0600 TOML config, a 0600 local token, and a 0600 `active` file naming
the example provider; `agent-router use <name>` rewrites that file. `agent-router
serve` loads and validates the config, resolves the token, registers protocol
adapters, binds `127.0.0.1`, and runs an HTTP server. A Claude Code request to
`POST /v1/messages` or `POST /v1/messages/count_tokens` passes, in order,
through token authentication, body-size and JSON checks, the Anthropic ingress
adapter (which parses the request into a canonical request), active-provider
selection (which re-reads the `active` file when it has changed since the value
in memory), the route resolver (which selects the upstream model in the active
provider's model map), protocol selection (which prefers
the provider's Anthropic-compatible endpoint and otherwise uses its
OpenAI-compatible endpoint), the selected upstream adapter, and the ingress
adapter again to encode the canonical response, token count, or SSE events. An OpenAI-compatible upstream runs the canonical
request through the OpenAI translation on the way out and the response or
stream back through it on the way in. One request logger records metadata and
the upstream error message allowed by R48, through a redactor shared by the
log file, stdout, stderr, and error bodies.

The canonical request keeps the original Anthropic JSON plus the routing fields
the service needs: the client model name, the streaming flag, the selected
protocol headers, and the routed upstream model. The Anthropic-compatible path
forwards the original JSON unchanged; the OpenAI-compatible path translates its
messages, tools, and scalar fields. This keeps pass-through fidelity and
translation in one internal model.

## Stack

| Concern | Choice | Why |
|---|---|---|
| Language and packaging | Python 3.12+, `uv`, `pyproject.toml` | Mature async HTTP/SSE, stdlib TOML, one-command source runs, strong test tooling (ADR 0001) |
| HTTP ingress | Starlette + Uvicorn | ASGI streaming, loopback binding, small surface |
| Upstream HTTP | `httpx` | Async streaming, timeouts, connection pooling |
| Configuration | `tomllib` + frozen dataclasses + explicit validator | No extra dependency; exact field paths; validator controls error text and redaction (ADR 0003) |
| Logging | stdlib `logging` + JSONL handler | Metadata-only records with one redactor |
| Tests | `pytest`, `pytest-asyncio`, `coverage.py` | Pure-function unit tests and in-process e2e |
| Static checks | `ruff`, `mypy` | Fast formatting, lint, and type checks |
| CI | GitHub Actions | Required `check` and `e2e` jobs |

`uv` replaces pip and virtualenv management; `uv run` and `uv tool install .`
are both supported. No database, container, or hosted service is involved.

## Modules

Each module has a small interface and hides substantial behavior. Tests go
through the interface only.

| Module | Interface | Hides |
|---|---|---|
| `cli` | `main(argv) -> int`; `init(args)`, `serve(args)`, `use(args)` | Argument parsing, file modes, token creation, signal handling, startup text, and writing the active provider |
| `config` | `load(path) -> Config` | TOML parsing, `${ENV_VAR}` expansion, config-file permission check, provider validation with field paths including each provider's model map, and generic parsing of `<protocol>_base_url` fields |
| `routing` | `resolve(provider, model) -> Route` | Exact then longest-prefix-wildcard then `default` matching inside one provider's model map, and the upstream model it selects |
| `selection` | `Selector(config, path).current() -> str`; `path_for(config)`, `read(path)`, `write(path, name)` | The `active` file: one line, 0600, change detection by mtime, keeping the last valid provider, and one warning per distinct bad value |
| `adapters` | `register_ingress`, `register_upstream`, `get_ingress`, `get_upstream`, `select_upstream(provider)`, `validate_protocols(config)`; `CanonicalRequest`, `SseEvent`, `Usage`, `UpstreamResult`, `UpstreamStream` | The canonical request/result/stream model including the upstream error message, the protocol registry, startup validation of configured protocol names, and the registration-order preference for a provider that exposes several protocols |
| `auth` | `generate_token`, `load_token`, `authorize(headers, token) -> bool` | Cryptographically secure token creation, 0600 storage and token-file mode check, constant-time header comparison |
| `ingress.anthropic` | `parse(body, headers) -> CanonicalRequest`, `encode_message(...)`, `encode_count_tokens(...)`, `encode_stream(event) -> bytes` | Anthropic field parsing, protocol-header selection, canonical response construction, SSE event encoding |
| `translation.openai` | `to_openai_request`, `to_anthropic_response`, `translate_stream` | All Anthropic-to-OpenAI and OpenAI-to-Anthropic mappings, including tool-call accumulation |
| `upstream.anthropic` | `send(request, provider, timeout) -> UpstreamResult \| UpstreamStream`, `count_tokens(...) -> UpstreamResult` | URL and auth-header assembly, transparent forwarding, SSE parsing and usage collection, streamed response passing, and upstream error message extraction |
| `upstream.openai` | `send(request, provider, timeout) -> UpstreamResult \| UpstreamStream` | Chat Completions URL and auth, upstream SSE parsing, upstream error message extraction, calls into `translation.openai` for buffered and streamed responses |
| `service` | `create_app(config, token, logger) -> ASGI app` | Authentication order, body limit, request lifecycle, error rendering with the upstream error message, cancellation, logging middleware |
| `errors` | `error_response(status, type, message)`, `map_upstream(status)`, `upstream_message(body)` | Anthropic error envelope, redacted messages, status-to-error-type mapping, and extraction of the only upstream error field the service may use |
| `logging` | `RequestLog.record(...)`, `redact(text) -> str` | JSONL sink, file and directory modes, credential redaction, and the upstream error message field |

Protocol-specific knowledge lives only in `ingress.anthropic`,
`translation.openai`, `upstream.anthropic`, and `upstream.openai`. The service,
auth, routing, logging, errors, and CLI see canonical requests and results, so
a future official API or Codex ingress adds an adapter module and a
registration line (ADR 0002).

## Data

Nothing long-lived is stored except four files, all under
`~/.agent-router/`:

| Path | Mode | Contents |
|---|---|---|
| `config.toml` | 0600 | Server host and port, upstream timeout and body limit, providers with `api_key`, one `<protocol>_base_url` per declared protocol, and a `models` map, logging level and path |
| `token` | 0600 | The local access token: at least 32 random bytes, printed as `ANTHROPIC_AUTH_TOKEN` |
| `active` | 0600 | One line: the name of the active provider, written by `use` and re-read by a running `serve` |
| `logs/agent-router.log` | 0600 (directory 0700) | One JSONL record per request, plus startup records; no message bodies, tool data, or secrets, with the upstream error message allowed by R48 as the only body-derived field |

Secrets exist only in the config file, the token file, and environment
variables referenced by `${VAR}`. They are expanded into memory at load time,
never written to logs, and masked by `logging.redact` everywhere else.

The config uses nested TOML tables. Each provider owns a `models` map from an
exact Claude Code model name or a trailing-`*` prefix wildcard to the upstream
model that provider expects; `default` is the reserved fallback key. There is no
top-level route table, so switching the active provider switches every model
name with it, and a provider's model map can never disagree with the provider
that serves it. Claude Code's model name is never sent upstream implicitly
because third-party providers, including Anthropic-compatible ones such as a
llama.cpp host serving DeepSeek, expect their own model name. A
provider declares each protocol it exposes with a `<protocol>_base_url` field;
at least one is required. Built-in registration order makes `anthropic` the
preferred protocol when a provider declares several, because it needs no
translation. The field-name pattern is the schema extension point: a new
protocol needs an adapter registered under its name, and its
`<protocol>_base_url` becomes valid without changing the config schema;
`validate_protocols` rejects a field whose protocol has no adapter at startup.

Only the active provider serves a request. `agent-router use <name>` writes the
name to `active`; `serve` resolves that name to a provider at startup and
before every request, re-reading the file when its mtime changed. Provider
definitions and their model maps stay in the config, which is still read only
at startup, so a switch moves no credentials onto a command line and needs no
restart. The mtime check costs one `stat` per request. A missing or unreadable
value keeps the last valid provider in effect and warns once, so a typo in the
file cannot break a running session. Only at startup is an unusable value
fatal, whether it is missing, empty, or names no configured provider, because
there the operator can still see the error and the command that fixes it.

```toml
[server]
host = "127.0.0.1"
port = 8787
# Upstream timeout in seconds (default 120) and request-body limit in bytes
# (default 33554432). Both are optional.
# timeout_seconds = 120
# max_body_bytes = 33554432

[providers.example-anthropic]
api_key = "${EXAMPLE_API_KEY}"
anthropic_base_url = "https://provider.example.com"

[providers.example-anthropic.models]
"claude-*" = "deepseek-r1"
default = "deepseek-r1"

[providers.example-openai]
api_key = "${EXAMPLE_OPENAI_KEY}"
openai_base_url = "https://provider.example.com/v1"

[providers.example-openai.models]
"claude-*" = "gpt-compatible-model"

[logging]
level = "info"
```

## Repository layout

```
pyproject.toml            Package metadata, dependencies, entry point
uv.lock                   Reproducible dependency lock
Makefile                  `check` and `e2e`
src/agent_router/
  cli.py                  `init`, `serve`, and `use`
  config.py               Config loading and validation
  routing.py              Per-provider route resolution
  selection.py            The `active` provider file and change detection
  adapters.py             Protocol adapter registry
  auth.py                 Token creation, loading, and comparison
  ingress/anthropic.py    Anthropic request parsing and response/SSE encoding
  translation/openai.py   Anthropic <-> OpenAI protocol translation (pure)
  upstream/anthropic.py   Anthropic-compatible upstream client
  upstream/openai.py      OpenAI-compatible upstream client
  service.py              ASGI app, middleware, request lifecycle
  errors.py               Anthropic error envelope and upstream mapping
  logging.py              JSONL request log and redactor
  __main__.py             `python -m agent_router`
tests/
  unit/                   Pure-module tests
  e2e/                    Router plus mock upstream servers
scripts/
  check_secrets.py        Secret scan used by `make check`
  check-docs.py           Document contract check copied from the plugin template
.github/workflows/ci.yml  `check` and `e2e` jobs, required on `main`
docs/                     Requirements, this document, ADRs, module notes, backlog
CLAUDE.md                 Commands and rules for a fresh build context
README.md                 User setup and Claude Code instructions
```

## Make targets

| Target | Contents |
|---|---|
| `make check` | `uv sync --frozen`; `uv run ruff format --check`; `uv run ruff check`; `uv run mypy src`; `uv run pytest tests/unit` with an 85% line-coverage floor over `src/agent_router`; `uv run python scripts/check_secrets.py`; `python3 scripts/check-docs.py` |
| `make e2e` | `pytest tests/e2e`; each test starts the ASGI app in-process or on an ephemeral loopback port and a mock upstream with `uvicorn`; no Internet access and no real keys |

CI runs both on every pull request as the required checks `check` and `e2e`,
and both are required on `main` through branch protection. The walking
skeleton sets this up.

## Testing

| Level | Covers | How |
|---|---|---|
| Unit | Config parsing, env expansion, permission checks, per-provider route matching, active-provider selection, protocol preference, adapter registry, both translation directions, stream event encoding, error mapping, redactor | `pytest`; pure functions called directly; no sockets |
| End to end | Auth, health, non-streaming and streaming text, tool round trips, error status mapping, timeouts, body limit, redaction, both upstream protocols, the both-protocol preference, and switching provider between two requests of one running server | `pytest` + `pytest-asyncio`; real ASGI app and mock `uvicorn` upstreams on loopback |

The coverage floor is 85% of `src/agent_router` lines. CLI glue and Uvicorn
wiring are exercised in e2e rather than unit tests. Every acceptance criterion
in the backlog becomes at least one test.

## Deployment

agent-router runs on the user's macOS or Linux machine; there is no hosted
deployment. Users install it from a checkout or tag with
`uv tool install .` (or run `uv run agent-router`), then run `init` and
`serve`. A release is a Git tag cut only after `make check` and `make e2e` pass
on `main`. Release verification is a local smoke run of `init`, `serve`,
`GET /health`, and one request against a mock upstream, followed by the manual
acceptance in the README with a real third-party provider (requirement 47).

## Decisions without an ADR

- **Stream, never buffer.** Streaming responses forward each upstream event as
  it arrives; buffering would break Claude Code's incremental output (R18,
  R32).
- **Canonical stream events.** The upstream adapter decodes the provider's
  stream into `SseEvent` values and collects `Usage` while they flow; the
  ingress adapter encodes them for the client. The service forwards events one
  at a time and never parses an event payload, and it writes the single request
  record from the response generator so the record can carry the tokens of a
  completed stream (R36).
- **One handler, two operations.** Messages and `count_tokens` share the
  authentication, body limit, routing, logging, and error path. The operation
  selects only the upstream adapter call and the ingress encoder, so a new
  operation does not duplicate the lifecycle (R19, R39).
- **Limits are configuration.** The 32 MiB body limit and the 120-second
  upstream timeout are validated `server` fields rather than constants, so a
  deployment can tune them and a bad value fails startup (R15).
- **Prefer the Anthropic-compatible endpoint by registration order.** The
  adapter registry owns the preference order and built-ins register `anthropic`
  before `openai`, so a provider that exposes both always takes the path with
  less translation and routing never hardcodes a protocol name; the chosen
  protocol is logged (R23, R39). A protocol registered later is used only when
  the provider declares no earlier one.
- **Upstream error diagnostics.** The upstream adapter extracts the body's
  string `error.message` into `UpstreamResult`, so the service stays
  protocol-agnostic. The service appends it, redacted, to the client error
  message and logs it in its own field, which makes a provider's 4xx or 5xx
  diagnosable from the response and the log without exposing the rest of the
  body (R27, R37, R39, R48).
- **One mutable input.** Configuration is re-read only at startup; there is no
  hot reload, database, or background worker. The `active` file is the single
  exception, because switching providers is the one change that must not
  interrupt a session (ADR 0004; R50, R51).
- **Local security boundary.** Loopback binding plus a per-install token is the
  whole authentication model; TLS and remote deployment are out of scope
  (R10, R11).
