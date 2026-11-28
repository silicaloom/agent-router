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
uv run agent-router init      # creates ~/.agent-router/ (0700) with config and token
```

Edit `~/.agent-router/config.toml` to point at your providers and set the
environment variables it references. Every route names the provider's own
model; Claude Code's model name is never sent to the provider. An
OpenAI-compatible-only provider looks like this, with the key read from an
environment variable:

```toml
[providers.my-openai]
api_key = "${MY_OPENAI_API_KEY}"
openai_base_url = "https://api.provider.example.com/v1"

[routes."claude-sonnet-4-5"]
provider = "my-openai"
model = "provider-model-name"
```

A provider that declares `anthropic_base_url` uses that endpoint without
translation, even when `openai_base_url` is also present. A provider that
declares only `openai_base_url` has its requests and responses translated.

```sh
uv run agent-router serve
```

Startup prints the listener, the lines Claude Code needs, and the config and
log paths:

```sh
ANTHROPIC_BASE_URL=http://127.0.0.1:8787
ANTHROPIC_AUTH_TOKEN=<your local token>
```

Run Claude Code with those two variables in its environment. `GET /health`
reports the version and loaded provider names without calling an upstream.
Stop the service with Ctrl+C (SIGINT) or `kill` (SIGTERM); it exits 0 and
flushes the request log.

The request log is `~/.agent-router/logs/agent-router.log` (0600, directory
0700). It records metadata only: time, request id, model, route, provider,
protocol, upstream model, streaming flag, status, duration, input/output
tokens, and the error category. Message bodies, tool data, and credentials
never appear in it, and the same redactor applies to printed errors. The
upstream timeout defaults to 120 seconds (`server.timeout_seconds`) and request
bodies are limited to 32 MiB (`server.max_body_bytes`); exceeding either returns
504 or 413 in the Anthropic error envelope.

## Test

```sh
make check   # format, lint, mypy, unit tests with 85% coverage, secret scan, docs
make e2e     # router plus mock upstreams on loopback; no Internet, no real keys
```

## Deployment

There is no hosted deployment. agent-router is a local process on the user's
machine, installed from a checkout or a release tag with `uv tool install .`
(or run in place with `uv run agent-router`). A release is a Git tag cut only
after `make check` and `make e2e` pass on `main`, followed by a local smoke run
of `init`, `serve`, `/health`, and one request against a mock upstream.

## Security

`~/.agent-router/config.toml` and `~/.agent-router/token` must be mode 0600;
`serve` refuses to start and prints the exact `chmod` command if they are
readable by group or others. The server binds only to `127.0.0.1`, `::1`, or
`localhost`, and every `/v1/` request must carry the local token in
`Authorization: Bearer <token>` or `x-api-key`.
