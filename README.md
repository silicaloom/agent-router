# agent-router

A local API router for coding agents. The first version lets Claude Code use
third-party providers that expose an Anthropic-compatible or an
OpenAI-compatible API: when both are available, requests take the
Anthropic-compatible path unchanged; when only OpenAI-compatible is available,
agent-router translates streaming, tool calls, and system prompts. API keys are
read only from a protected config file or environment variables, and the
repository contains no real secrets.

Requirements: [docs/requirements.md](docs/requirements.md)

## Install and run

agent-router runs on macOS 13+ and Linux from source. Install
[uv](https://docs.astral.sh/uv/) first.

```sh
git clone https://github.com/silicaloom/agent-router.git
cd agent-router
uv sync
uv run agent-router init      # creates ~/.agent-router/ (0700) with config, token, and active
```

Edit `~/.agent-router/config.toml` to point at your providers and set the
environment variables it references. Each provider owns a `models` table that
maps a Claude Code model name, or a trailing-`*` prefix wildcard, to the model
that provider expects; `default` is the fallback for a name no other pattern
matches. Claude Code's model name is never sent to the provider. An
Anthropic-compatible-only provider looks like this, with the key read from an
environment variable:

```toml
[providers.my-anthropic]
api_key = "${MY_ANTHROPIC_API_KEY}"
anthropic_base_url = "https://api.provider.example.com"

[providers.my-anthropic.models]
"claude-*" = "provider-model-name"
```

An OpenAI-compatible-only provider is configured the same way with
`openai_base_url`, and its requests and responses are translated, including
streaming and tool calls:

```toml
[providers.my-openai]
api_key = "${MY_OPENAI_API_KEY}"
openai_base_url = "https://api.provider.example.com/v1"

[providers.my-openai.models]
"claude-sonnet-4-5" = "provider-model-name"
```

The `openai_base_url` includes the provider's version segment, such as `/v1`
or `/api/v3`; agent-router appends only `/chat/completions`. A bare host gets
the conventional `/v1`.

A provider that declares `anthropic_base_url` uses that endpoint without
translation, even when `openai_base_url` is also present. A provider that
declares only `openai_base_url` has its requests and responses translated.
Both kinds can be configured in the same file. Every request goes to the one
active provider, whose `models` table resolves the model name, so changing the
active provider changes the upstream model names with it.

```sh
uv run agent-router serve
```

Startup prints the listener, the lines Claude Code needs, and the config and
log paths:

```sh
ANTHROPIC_BASE_URL=http://127.0.0.1:8787
ANTHROPIC_AUTH_TOKEN=<your local token>
```

Run Claude Code with those two variables in its environment. `ANTHROPIC_MODEL`
and `ANTHROPIC_SMALL_FAST_MODEL` are optional: set them to a model name that
matches one of the active provider's patterns (for example `claude-sonnet-4-5`)
when Claude Code would otherwise request a model you have not configured. The
matched pattern then sends the provider's own model name upstream, so the value
you set is the Claude Code name, not the provider's. `GET /health` reports the
version, the loaded provider names, and the active provider without calling an
upstream. Stop the service with Ctrl+C (SIGINT) or `kill` (SIGTERM); it exits 0
and flushes the request log.

## Switch providers

`agent-router use` changes which provider serves requests, with no restart and
no change to your Claude Code session:

```sh
uv run agent-router use              # active provider and every provider's protocols
uv run agent-router use my-openai    # make my-openai the active provider
```

The choice is stored in `~/.agent-router/active` (0600, one line), next to the
config file. `serve` reads it at startup and re-reads it before each request, so
the next request uses the new provider while a request already in flight keeps
the one it started with. An unknown name is rejected with the list of
configured providers and leaves the file unchanged. If `active` becomes missing,
empty, or unknown while the server runs, the last valid provider stays in effect
and one warning per distinct bad value is logged. At startup any unusable
value — missing, empty, or unknown — stops `serve` with the path and the
command that fixes it, because the operator can still see the error.
`init` creates `active` naming the first sample provider and never overwrites
an existing one.

The request log is `~/.agent-router/logs/agent-router.log` (0600, directory
0700). It records metadata only: time, request id, model, route, provider,
protocol, upstream model, streaming flag, status, duration, input/output
tokens, the error category, and, when the provider sends one, its error
message in the `upstream_message` field. That message is the only body-derived
content in the log: it is redacted and capped at 500 characters, it also
appends to the error returned to the client, and no other part of the provider
body appears. Message bodies, tool data, and credentials never appear in it,
and the same redactor applies to printed errors. The
upstream timeout defaults to 120 seconds (`server.timeout_seconds`) and request
bodies are limited to 32 MiB (`server.max_body_bytes`); exceeding either returns
504 or 413 in the Anthropic error envelope.

## Test

```sh
make check   # format, lint, mypy, unit tests with 85% coverage, secret scan, docs
make e2e     # router plus mock upstreams on loopback; no Internet, no real keys
```

## Manual acceptance

Run this checklist with a real third-party provider before a release; the
automated suite uses mocks only. Never commit the config or token you use.

With an OpenAI-compatible-only provider:

- [ ] Configure it with a `${ENV_VAR}` key, serve, and point Claude Code at the
      printed `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN`.
- [ ] Ask for a paragraph-long answer; the text arrives incrementally and the
      final answer completes.
- [ ] Ask Claude Code to read a file, modify it, and run the tests; the
      streamed tool call, the tool result, and the final answer all complete,
      and the file change is real.
- [ ] The request log has one record per request with protocol `openai`,
      status, route, upstream model, and token counts, and contains no message
      bodies, system prompts, tool arguments or results, API keys, or the local
      token.
- [ ] Run `agent-router use <other-provider>` and send another request; it goes
      to the other provider with no restart of `serve` or of Claude Code.

With a provider that supports both protocols:

- [ ] Configure one provider with both `anthropic_base_url` and
      `openai_base_url`, serve, and repeat the streaming answer and the file
      read, modify, and test round trip.
- [ ] The log records protocol `anthropic` for each request, and the provider's
      own request log shows the Anthropic-compatible body unchanged.
- [ ] The log still contains no keys, bodies, or tool data.

## Deployment

There is no hosted deployment. agent-router is a local process on the user's
machine, installed from a checkout or a release tag with `uv tool install .`
(or run in place with `uv run agent-router`). A release is a Git tag cut only
after `make check` and `make e2e` pass on `main`, followed by a local smoke run
of `init`, `serve`, `/health`, and one request against a mock upstream.

## Security

`~/.agent-router/config.toml` and `~/.agent-router/token` must be mode 0600;
`serve` refuses to start and prints the exact `chmod` command if they are
readable by group or others. `active` is written 0600 and holds only a provider
name, never a credential. The server binds only to `127.0.0.1`, `::1`, or
`localhost`, and every `/v1/` request must carry the local token in
`Authorization: Bearer <token>` or `x-api-key`.
