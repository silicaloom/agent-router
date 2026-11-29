# agent-router Requirements

Status: Approved

## Goal

agent-router is a local API router for coding agents, first targeting Claude Code.
Claude Code points `ANTHROPIC_BASE_URL` at agent-router; agent-router exposes an
Anthropic Messages API-compatible entry point and routes each request to a
third-party upstream that may offer an Anthropic-compatible API, an
OpenAI-compatible API, or both. When a provider supports both, agent-router
uses the Anthropic-compatible interface and forwards the request with minimal
changes; when a provider supports only OpenAI-compatible, agent-router converts
the request and response, including streaming, tool calls, and system prompts.
The first version runs on macOS and Linux through a single CLI with a TOML
configuration file. API keys come only from a 0600 config file or
environment-variable references; the repository and code contain no real
secrets; a local access token and redacted logs protect the service. The
architecture is modular so later versions can add official provider APIs and
other agents such as Codex without reworking ingress, routing, authentication,
logging, or the CLI.

## Requirements

### CLI and configuration

1. Provide an executable `agent-router` command with `init`, `serve`, `use`,
   and `--version`; an unknown subcommand or flag exits non-zero and prints
   usage.
2. `agent-router init` creates `~/.agent-router/` (mode 0700),
   `config.toml` (mode 0600) with a commented example, and `active` (mode 0600)
   naming the example's first provider. The example covers (a) a provider that
   exposes only an Anthropic-compatible interface and (b) an
   OpenAI-compatible-only provider, using placeholder base URLs and
   `${ENV_VAR}` key references, and each provider's `models` table names that
   provider's own upstream model. An existing config is not overwritten unless
   `--force` is passed; the command prints the next steps.
3. `agent-router init` creates `~/.agent-router/token` (mode 0600) containing
   at least 32 bytes of cryptographically secure random local access token;
   an existing token file is preserved.
4. `agent-router serve` reads `~/.agent-router/config.toml` by default and
   accepts `--config <path>`. A missing config, TOML syntax error, field type
   error, or provider without a usable `models` table exits non-zero with a
   message naming the file path and the failing field path, and never echoes
   field values.
5. The config is TOML and includes `server.host` (default `127.0.0.1`),
   `server.port`, `providers.<name>.api_key`, `providers.<name>.models`, and
   `logging`. Each provider names each protocol it supports explicitly with
   `anthropic_base_url` and/or `openai_base_url` (both are third-party
   endpoints), and has at least one of them. A provider's `models` table maps a
   Claude Code model name or prefix wildcard to that provider's upstream
   `model`. There is no top-level route table: the model mapping belongs to the
   provider that serves it.
6. An `api_key` value is either a literal or an `${ENV_VAR}` reference. If a
   referenced environment variable is missing, `serve` fails to start and
   names only the missing variable.
7. The config file and token file must have mode 0600; `init` creates them as
   0600. If either file is group- or other-readable, `serve` refuses to start
   and prints the exact `chmod` command to fix it; it never changes file modes
   automatically.
8. No file in the repository—source, sample config, fixtures, or build
   artifacts—contains a real secret. Samples use only `CHANGE_ME` or
   `${ENV_VAR}` placeholders. `.gitignore` excludes local config, `.env`, logs,
   and token files.
9. `make check` runs a secret scan that fails on patterns shaped like real
   credentials (`sk-`, `sk-ant-`, `AKIA`, and similar), excluding explicitly
   allowed placeholders. Source code hardcodes no API key, access token, or
   upstream credential.

### Local service and access control

10. `serve` accepts only loopback addresses. A `server.host` other than
    `127.0.0.1`, `::1`, or `localhost` fails startup; v1 does not listen on a
    LAN or a remote interface.
11. `serve` loads the local access token and requires every API request to
    carry a matching token in either `Authorization: Bearer <token>` or
    `x-api-key: <token>`. A missing or wrong token returns HTTP 401 with an
    Anthropic error JSON body, and the request never reaches routing or an
    upstream.
12. On successful startup, `serve` prints the actual listener address, the
    `ANTHROPIC_BASE_URL` and `ANTHROPIC_AUTH_TOKEN` assignment lines, the active
    provider, the config path, and the log path. It prints no upstream API key.
13. `GET /health` returns 200 and JSON without calling an upstream; the body
    includes the version, listener address, loaded provider names, and the
    active provider, and no secrets.
14. On SIGINT or SIGTERM, `serve` stops accepting new requests, closes
    in-flight connections, flushes logs, and exits with 0.
15. Request bodies are limited to 32 MiB by default; a larger body returns 413
    with an Anthropic error JSON body. Upstream timeout is configurable and
    defaults to 120 seconds; a timeout returns 504.

### Ingress compatibility

16. Implement `POST /v1/messages` for both non-streaming and streaming
    requests. Parse the Anthropic Messages fields `model`, `max_tokens`,
    `messages`, `system`, `tools`, `tool_choice`, `stream`, `temperature`,
    `top_p`, `stop_sequences`, `metadata`, `cache_control`, `thinking`, and the
    `anthropic-beta` header; ignore unknown but harmless fields instead of
    rejecting the request.
17. A non-streaming response is Anthropic Message JSON with `id`,
    `type: message`, `role`, `content` blocks, `model`, `stop_reason`,
    `stop_sequence`, and `usage.input_tokens`/`output_tokens`.
18. A streaming response is an Anthropic SSE event sequence: `message_start`,
    paired `content_block_start`/`content_block_delta`/`content_block_stop`,
    `message_delta`, and `message_stop`, in a valid order with valid fields.
    Text and tool-argument deltas are forwarded event by event, never buffered
    as a whole.
19. Implement `POST /v1/messages/count_tokens`: forward to an
    Anthropic-compatible upstream; for an OpenAI-compatible upstream, return a
    locally estimated `input_tokens` without calling the upstream.
20. Unknown paths return 404, wrong methods return 405, and invalid JSON
    returns 400, all with Anthropic error JSON bodies.

### Routing and upstream protocols

21. Select a route from the request `model` within the active provider's
    `models` table by exact match first, then the longest matching prefix
    wildcard (such as `claude-*`), then an optional `default` key. If nothing
    matches, return 400 and list that provider's model patterns.
22. The active provider and the matched pattern resolve to the upstream model
    the provider expects. Third-party providers—including Anthropic-compatible
    ones such as a llama.cpp host serving a DeepSeek model—expect their own
    model name, not Claude Code's, so every pattern maps to an explicit value
    and a provider whose `models` table is missing, not a table, or empty fails
    config validation at startup.
23. Protocol selection is deterministic: if the provider declares
    `anthropic_base_url`, use the Anthropic-compatible interface and do not
    translate; otherwise use `openai_base_url` and translate. A provider that
    supports both always takes the Anthropic-compatible path in v1. The chosen
    protocol is recorded in the request log.
24. Anthropic-compatible upstream: send `POST <anthropic_base_url>/v1/messages`,
    replace the authorization header with that provider's `api_key`, and
    preserve streaming, tools, system prompts, `cache_control`, and other
    request semantics without rewriting the response body.
25. OpenAI-compatible upstream: send `POST <openai_base_url>/chat/completions`
    and handle a `/v1` prefix or trailing slash in `openai_base_url` without
    producing a duplicate path.
26. Never forward the client access token, cookies, or request headers
    unrelated to the upstream call. Forward `anthropic-beta` only on the
    Anthropic-compatible protocol, never to an OpenAI-compatible upstream.
27. Upstream non-2xx responses map to Anthropic error JSON while preserving
    the HTTP status: 401 to `authentication_error`, 403 to `permission_error`,
    404 to `not_found_error`, 429 to `rate_limit_error`, and 5xx to
    `api_error`. The error message names the provider and the status and, when
    the upstream body has a string `error.message`, includes it after the same
    redaction applied to logs; no other part of the upstream body is returned.
28. An upstream connection failure returns 502 and a timeout returns 504; the
    message names the provider and upstream address, without keys.
29. v1 does not implement fallback, automatic retry, load balancing, or a
    circuit breaker.

### Protocol translation (Anthropic ingress to OpenAI-compatible upstream)

30. Request translation: `system` (a string or text-block array) becomes an
    OpenAI system message; Anthropic text blocks, `tool_use`, and `tool_result`
    become OpenAI user/assistant/tool messages and `tool_calls`; `tools`
    become OpenAI function definitions; `tool_choice` values `auto`, `any`,
    `tool`, and `none` map to their OpenAI equivalents; `stop_sequences`
    becomes `stop`; `max_tokens` is passed upstream; `n` is fixed at 1; streaming
    requests set `stream_options.include_usage=true`.
31. Response translation: OpenAI text becomes Anthropic `text` blocks;
    `tool_calls` become `tool_use` blocks with the function-argument string
    parsed into the `input` object; `finish_reason` maps to `stop_reason`
    (`stop` to `end_turn`, `length` to `max_tokens`, `tool_calls` to
    `tool_use`, `content_filter` to `end_turn` with a logged warning).
32. Streaming translation: OpenAI `delta.content` becomes `text_delta`;
    `delta.tool_calls` (including fragmented `arguments`) emits a
    `content_block_start` for `tool_use` followed by `input_json_delta` events
    that form valid JSON by the end; `finish_reason` appears at the correct
    event position; the stream always ends with `message_delta` and
    `message_stop`.
33. Usage translation: OpenAI `usage.prompt_tokens`/`completion_tokens`
    become Anthropic `input_tokens`/`output_tokens`, reported in
    `message_delta` for streams. When the upstream omits usage, estimate it
    from characters and mark `usage_estimated` in the log.
34. On the OpenAI-compatible protocol, safely ignore the Anthropic-only fields
    `cache_control`, `thinking`, `metadata`, and the `anthropic-beta` header;
    they must never cause a request to fail. The Anthropic-compatible protocol
    preserves them.
35. v1 does not support image, document, or audio content blocks on the
    OpenAI-compatible protocol: such a block returns 400 naming the block type.
    The Anthropic-compatible protocol passes them through unchanged.

### Logging and redaction

36. Each request appends one structured JSON Lines record to
    `~/.agent-router/logs/agent-router.log` with the time, request id, model,
    route, provider, chosen protocol, upstream model, duration, HTTP status,
    streaming flag, input/output tokens, estimation flag, error category, and
    the upstream error message when the response body has one.
37. Logs never contain message bodies, system content, tool arguments or
    results, upstream API keys, the local access token, `Authorization` or
    `x-api-key` headers, or a complete upstream response body; the upstream
    error message allowed by requirement 48 is the only upstream body content
    a log may carry. Everything printed to stdout, stderr, or returned in
    error messages passes through the same redactor, which replaces
    credential-shaped values and `Bearer ...` with `[REDACTED]`.
38. The log directory is mode 0700 and the log file mode 0600. The log level is
    configurable (default `info`), and even `debug` never records the sensitive
    content listed in requirement 37.
48. An upstream error message is the upstream response body's `error.message`
    when that value is a string. Both upstream protocols put it in a request
    log field separate from the error category and in the client error
    message; it passes through the same redactor and is limited to 500
    characters after redaction. A body that is not JSON, or has no string
    `error.message`, leaves the log field null and the client message generic.

### Extensibility

39. The code separates ingress protocol adapters, route resolution,
    provider/protocol selection, outbound protocol translators,
    authentication, logging, and the CLI into modules with explicit
    interfaces. Authentication, routing, logging, and the CLI do not depend on
    a specific protocol.
40. Adding a provider that uses an already supported protocol requires
    configuration only, with no code change. The e2e suite demonstrates at
    least two configured providers and both ingress-to-upstream paths.
41. Adding a new upstream protocol (for example, an official provider API) or
    a new ingress agent format (for example, Codex) requires adding and
    registering one adapter module. It must not require modifying existing
    adapters, authentication, routing, logging, or the CLI. The adapter
    interface is documented and covered by a test-only dummy adapter.
42. Provider configuration names each supported protocol explicitly, so a
    future protocol can extend the schema without breaking existing config
    files. Unknown protocol fields or names produce clear validation errors.

### Delivery quality

43. `make check` passes locally: formatting and static checks, type checking,
    unit tests, and the secret scan. `make e2e` passes locally. CI runs both on
    every pull request.
44. `make e2e` uses no network and no real keys: local mock Anthropic-compatible
    and mock OpenAI-compatible upstreams cover non-streaming text, streaming
    text, a tool-call round trip, system prompts, 401/400/413/429/5xx/timeout
    mapping, `count_tokens`, access-token rejection, redaction, a
    both-protocol provider taking the Anthropic-compatible path, an
    OpenAI-only provider taking the translation path, and a switch of the
    active provider between two requests of one running server. Fake keys are
    generated at runtime.
45. Unit tests cover config parsing and `${ENV_VAR}` expansion, permission
    rejection, per-provider route matching (exact, wildcard, default, miss),
    required upstream model validation, active-provider selection including a
    missing file, an unknown name, and a changed file, protocol selection, both
    directions of system/tools/tool_use/tool_result mapping,
    streaming deltas and fragmented `tool_calls`, `finish_reason` and usage
    mapping, the redactor, and adapter registration.
46. README (English) gives macOS/Linux step-by-step instructions: how to run,
    `agent-router init`, configuring a third-party provider (Anthropic-only and
    OpenAI-only examples, each provider's model table naming the upstream
    model, including an environment-variable key reference),
    `agent-router serve`, `agent-router use` to switch providers without
    restarting, the Claude Code variables `ANTHROPIC_BASE_URL`,
    `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_MODEL`, and `ANTHROPIC_SMALL_FAST_MODEL`,
    and how to stop the service. Examples contain no real keys.
47. Manual acceptance: with a real third-party OpenAI-compatible-only
    provider, Claude Code through agent-router completes a streaming answer and
    a file read, modify, and test tool round trip; with a real provider that
    supports both protocols, the logs and upstream request confirm the
    Anthropic-compatible path is used without translation. The logs contain no
    keys, message bodies, or tool arguments.

### Switching providers

49. `agent-router use <name>` makes `name` the active provider. It validates
    the name against the configuration, writes it to the `active` file next to
    the config file (mode 0600, one line), and exits 0. An unknown name exits
    non-zero, lists the configured provider names, and leaves the file
    unchanged. `agent-router use` without a name prints the active provider and
    every configured provider with the protocols it declares, and writes
    nothing.
50. `serve` reads the `active` file at startup and re-reads it before routing a
    request whenever it has changed since the value in memory. A changed valid
    value applies to that request with no restart of `serve` and no change to
    the Claude Code session or its environment. A request already in flight
    keeps the provider it started with.
51. A missing or empty `active` file at startup fails startup with an error
    naming the path and the `use` command. While the server runs, an `active`
    file that is missing, empty, or names an unknown provider keeps the last
    valid provider in effect, adds one warning to the log per distinct bad
    value, and never fails or slows a request because of the selection.

## Out of scope

- The official Anthropic API as a first-class target. v1 guarantees only
  third-party Anthropic-compatible endpoints and makes no official-specific
  guarantees.
- The official OpenAI API and its proprietary features (Responses API,
  Realtime, audio, image generation, Assistants, Batch). v1 supports only
  third-party OpenAI-compatible Chat Completions.
- Codex or any other agent as an ingress client. The extensibility seam is
  required, but their adapters are not built in v1.
- Image, document, or audio inputs and multimodal output on the
  OpenAI-compatible protocol.
- Translating Anthropic extended thinking (`thinking`) into OpenAI semantics;
  the OpenAI-compatible protocol ignores it.
- Web management UI, usage dashboards, cost calculation, and billing.
- Multi-user operation, remote listening, LAN or public access, TLS
  termination, and reverse-proxy deployment.
- Fallback, automatic retry, load balancing, circuit breaking, and rate
  limiting.
- Automatic switching between providers; the active provider changes only when
  a person runs `agent-router use`.
- Config hot reload. Only the `active` file is re-read while the server runs;
  a change to `config.toml` still requires a restart.
- OS keychain storage, key rotation, and key-management UI.
- An OpenAI-compatible ingress endpoint; v1 exposes only Anthropic-compatible
  ingress.
- Installers, Homebrew, Docker, and single-file binaries; v1 runs from source.
- Log rotation and long-term archival.
- Emulating provider features an upstream does not offer, such as server-side
  prompt caching.
- Multi-candidate responses with `n` greater than 1.

## Constraints

- Platforms: macOS 13+ and Linux (x86_64/aarch64); Windows is not required.
- Runs from source or through a package manager with a single command and
  without Docker. The implementation language and dependencies are chosen in
  design, but must meet the platform and single-command requirements.
- Config format is TOML. Secrets exist only in 0600 files or environment
  variables.
- Project documents are in English because the repository is public.
- License: MIT, copyright holder SilicaLoom, year 2026.
- The repository provides `make check` and `make e2e`; CI uses GitHub Actions.
- Upstreams are third-party endpoints supplied by the user. v1 has no default
  official Anthropic or OpenAI endpoint and does not target them.
- The architecture must keep ingress protocols, routing, provider protocols,
  authentication, logging, and the CLI separable so official APIs and agents
  such as Codex can be added later without rework.
- The build workflow stops after each slice and waits for a manual `/clear`
  before continuing.

## Decisions

- **Document language**: English, because the project is public.
- **Upstream scope**: third-party endpoints only. A provider may expose an
  Anthropic-compatible interface, an OpenAI-compatible interface, or both.
  When both exist, the Anthropic-compatible interface is preferred and used
  without translation; an OpenAI-compatible-only provider is translated. The
  official Anthropic API is not a v1 target.
- **Upstream model mapping**: each provider's `models` table names that
  provider's model explicitly. Claude Code's model name is never assumed to be
  the provider's model name, including on Anthropic-compatible endpoints such
  as a llama.cpp host serving a DeepSeek model.
- **Copyright holder**: SilicaLoom.
- **Extensibility**: the architecture must leave seams for future official
  provider APIs and other agents such as Codex; v1 implements only the
  Anthropic-compatible ingress, the Anthropic-compatible upstream adapter, and
  the OpenAI-compatible upstream adapter.
- **Routing shape**: an Anthropic-compatible ingress; Claude Code connects only
  to agent-router, which routes to the configured third-party upstream.
- **v1 capability**: streaming, tool calls, and system prompts must work end to
  end; this is the minimum for Claude Code to be usable.
- **Key security**: `~/.agent-router/config.toml` (0600) accepts literal keys
  and `${ENV_VAR}` references; samples contain placeholders only; logs are
  redacted; the config is not committed.
- **CLI shape**: `init`, `serve`, and `use`; no wrapper that launches Claude
  Code automatically.
- **Provider switching**: switching is a subcommand that writes an `active`
  state file next to the config, not a `serve` flag and not a config edit. The
  server re-reads that file per request, so a switch needs no restart and does
  not interrupt a request in flight. Provider definitions and their model
  mappings stay in the config, and each provider owns the mapping for the
  models it serves, so switching a provider switches the model names with it.
  A bad `active` value keeps the last valid provider instead of failing
  requests.
- **License**: MIT.
- **CI**: GitHub Actions runs `make check` and `make e2e` on pull requests.
- **Build cadence**: stop after each slice and wait for a manual `/clear`.
- **Enhancements**: only local usage and request logging (redacted); no
  fallback, web panel, or config hot reload.
- **Platform and distribution**: macOS and Linux, run from source.
- **Access control**: bind only to `127.0.0.1` and require the local access
  token.
- **Upstream error diagnostics**: both upstream protocols log and return the
  upstream body's string `error.message`, redacted and capped at 500 characters;
  the log keeps it in a field separate from the error category, and no other
  upstream body content is logged or returned.
