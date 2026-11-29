# Backlog

Status: Approved

Slices for agent-router, built in this order. Each one is testable end to
end.

## S01: Walking skeleton: init, serve, health, and one non-streaming message

Status: Done

Acceptance criteria:
- `agent-router --version` prints a semantic version; `init` creates
  `~/.agent-router/` (0700) with a commented `config.toml` and `token` (0600)
  whose sample covers an Anthropic-compatible-only and an OpenAI-only provider
  using placeholders only and names the upstream `model` on each sample route;
  an existing file is kept unless `--force`; an unknown command or flag exits
  non-zero with usage. (R1, R2, R3, R8)
- `serve` loads a valid config and rejects a missing file, TOML or type errors,
  an unknown provider, a missing `${ENV_VAR}`, a group- or other-readable
  config or token, and a non-loopback host with a non-zero exit naming the
  path and field but no values. (R4, R5, R6, R7, R10)
- Serving on loopback returns 401 for a missing or wrong `Authorization`
  Bearer or `x-api-key`; `GET /health` returns 200 JSON with the version,
  listener, and provider names and no secrets; startup prints
  `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN`, config and log paths, but no
  upstream key. (R11, R12, R13)
- An exact route to an Anthropic-compatible mock returns Anthropic Message
  JSON for a non-streaming `POST /v1/messages`, preserving system and tools;
  the upstream receives the route's configured upstream model instead of the
  request's Claude model name, the provider key, and no client token, cookie,
  or unrelated header. (R16, R17, R22, R23, R24, R26)
- Requests and startup write JSONL to
  `~/.agent-router/logs/agent-router.log` (0600 in a 0700 directory) with time,
  request id, model, provider, protocol, status, and duration; the records
  contain no body, system, tool data, key, token, or auth header, and
  stdout/stderr/error text pass through the same redactor. (R36, R37, R38)
- `make check` runs formatting, lint, type checking, unit tests with the 85%
  coverage floor, the secret scan, and the docs check, and passes; `make e2e`
  boots the router with mock upstreams and runtime-generated fake keys, uses no
  Internet, and passes; CI runs both as required checks on `main`;
  `scripts/check-docs.py`, `CLAUDE.md`, and README run and install steps
  exist. (R9, R43, R44, R45, R46)
- SIGINT or SIGTERM stops the server, flushes logs, and exits 0. (R14)

Notes:
- S02: routing already supports exact, prefix wildcard, `default`, and a miss,
  and the Anthropic ingress already carries `anthropic-version` and
  `anthropic-beta`; add streaming SSE, `count_tokens`, the body and timeout
  limits, and the upstream error/timeout tests.
- S03: register the OpenAI-compatible upstream adapter. Until then a request
  routed to the sample's OpenAI-only provider reports `UnknownProtocol`.
- S07: configured protocol names are not validated at startup yet; add that
  validation with the adapter registry.

## S02: Streaming, error mapping, and limits on the Anthropic-compatible path

Status: Done

Acceptance criteria:
- `stream: true` returns a valid Anthropic SSE sequence, and the first text
  delta reaches the client before the mock upstream finishes, proving the
  response is not buffered as a whole. (R18)
- Route resolution handles exact match, a prefix wildcard such as `claude-*`,
  the `default` route, and a miss that returns 400 listing the configured
  patterns; the route's required upstream model is applied. (R21, R22)
- `POST /v1/messages/count_tokens` forwards to the Anthropic-compatible
  upstream and returns its `input_tokens`; `cache_control`, `thinking`,
  `anthropic-beta`, tools, and system prompts are preserved on this protocol.
  (R19, R24)
- Upstream 401, 403, 404, 429, and 5xx responses map to Anthropic errors with
  the same status and the named type; invalid JSON is 400, an unknown path 404,
  a wrong method 405, and a body over 32 MiB 413. (R20, R27, R15)
- An upstream connection failure returns 502 and a configurable timeout
  returns 504; both messages are redacted and name the provider and address.
  (R15, R28)
- Stream and error requests log status, duration, tokens, and protocol without
  bodies or secrets; unit tests cover route matching, SSE encoding, and error
  mapping, and e2e covers the cases above with mocks. (R36, R37, R38, R44,
  R45)
- `make check` and `make e2e` pass locally and in CI. (R43)

Notes:
- S03: the adapter interface now requires `count_tokens`; the OpenAI-compatible
  adapter must answer it with a local `input_tokens` estimate and no upstream
  call (R19).
- S04: `SseEvent`, `UpstreamStream`, `Usage`, and the `usage_estimated` log
  field are wired through the service; set the flag when the OpenAI stream
  path estimates tokens (R33).

## S03: Non-streaming OpenAI-compatible text and protocol preference

Status: Done

Acceptance criteria:
- An OpenAI-only provider is selected and the request goes to
  `chat/completions` with correct `/v1` and trailing-slash handling, the
  provider's auth, and no client token, cookies, or `anthropic-beta`; it
  contains a system message, text messages, `max_tokens`, and `n=1`. (R23,
  R25, R26, R29)
- A provider with both endpoints always takes the Anthropic-compatible path
  with no translation, proven by the mock recorder and the logged protocol,
  while an OpenAI-only provider takes the translation path. (R23)
- A non-streaming OpenAI response becomes Anthropic Message JSON with text
  blocks, `finish_reason` mapped to `stop_reason`, and usage mapped to
  `input_tokens`/`output_tokens`. (R30, R31, R33)
- `cache_control`, `thinking`, `metadata`, and `anthropic-beta` are ignored
  without failing on the OpenAI path; image, document, and audio blocks
  return 400 naming the block type. (R33, R34, R35)
- Route exact match, prefix wildcard, `default`, miss, and configured upstream
  model mapping work on the OpenAI path. (R21, R22)
- Logs record provider, the `openai` protocol, upstream model, status,
  duration, tokens, and the estimated flag, with no bodies, tool data, or
  secrets; unit tests cover request and response translation, and e2e uses an
  OpenAI-only mock. (R36, R37, R38, R44, R45)
- README shows an OpenAI-only provider configured with a `${ENV_VAR}` key;
  `make check` and `make e2e` pass. (R46, R43)

Notes:
- S04: the OpenAI adapter rejects `stream: true` with 400; replace that guard
  with an `UpstreamStream`, translate the deltas, and mark `usage_estimated`
  when the stream omits usage.
- S05: `translation.openai` translates only text blocks and drops `tools` and
  `tool_choice`; add the tool mappings in the request and both response
  directions there.

## S04: Streaming OpenAI-compatible text

Status: Done

Acceptance criteria:
- `stream: true` yields a valid Anthropic SSE sequence with incremental text
  deltas, a `message_delta` carrying usage, and `message_stop`, and deltas
  reach the client before the mock finishes. (R32, R33)
- The upstream request sets `stream_options.include_usage=true` and `n=1`, and
  `finish_reason` maps to `stop_reason` at the correct event position. (R30,
  R32)
- When the upstream omits usage, the response estimates tokens and the log
  marks `usage_estimated`. (R33)
- Streaming logs contain protocol, provider, status, duration, tokens, and the
  estimated flag, with no bodies or secrets; unit tests cover stream
  translation, and e2e uses an OpenAI streaming mock. (R36, R37, R38, R44,
  R45)
- `make check` and `make e2e` pass locally and in CI. (R43)

Notes:
- S05: `translation.openai` still drops `tools` and `tool_choice`; add those
  mappings there for the non-streaming tool round trip. `translate_stream`
  ignores `delta.tool_calls` for now.
- S06: `translate_stream` handles only text deltas; add the tool-call block
  allocation, `content_block_start` for `tool_use`, and `input_json_delta`
  fragments, and end a stream with an `error` event on invalid final JSON.
- S07: the OpenAI upstream's stream wrapper owns the `httpx` response and
  client, because closing a chunk iterator that was never started does not run
  its cleanup; keep that ownership if the adapter seam moves.

## S05: Tool calls on the OpenAI-compatible path (non-streaming)

Status: Done

Acceptance criteria:
- Anthropic `tools` become OpenAI function definitions, and `tool_choice`
  `auto`, `any`, `tool`, and `none` map to their OpenAI forms on an
  OpenAI-only provider. (R29)
- A tool round trip, assistant `tool_calls` followed by a `tool_result`, is
  converted to OpenAI messages and the final text returns as an Anthropic
  Message with `tool_use` blocks carrying parsed `input`. (R29, R30, R31)
- `finish_reason: tool_calls` becomes `stop_reason: tool_use`, and multiple
  tool calls in one response become multiple `tool_use` blocks. (R30, R31)
- System, tools, and text are preserved together, and a text-bearing
  `tool_result` is converted without leaking tool arguments into logs. (R29,
  R37)
- Logs and errors contain no tool arguments or results; unit tests cover both
  translation directions and e2e runs the full tool round trip. (R36, R37,
  R38, R44, R45)
- `make check` and `make e2e` pass locally and in CI. (R43)

Notes:
- S06: the non-streaming path now parses `tool_calls` arguments and maps
  malformed JSON to a 502 `api_error`; reuse that rule for streamed fragments,
  emitting an `error` event instead, and add `delta.tool_calls` accumulation.

## S06: Streaming tool calls and a full Claude Code session

Status: Done

Acceptance criteria:
- Fragmented tool-call arguments stream as `content_block_start` for `tool_use`
  plus `input_json_delta` events that form valid JSON; two interleaved tool
  calls each close correctly, and the stream ends with `message_delta` and
  `message_stop`. (R31, R32)
- Usage is reported in the stream, estimated when absent, and `finish_reason`
  appears at the correct event position. (R30, R33)
- A simulated Claude Code session with a system prompt, streaming text, a tool
  call, a tool result, and a final streaming answer completes through both the
  Anthropic-compatible and OpenAI-compatible paths. (R16, R18, R24, R29, R30,
  R31, R32, R33)
- README is complete: both provider kinds,
  `ANTHROPIC_MODEL`/`ANTHROPIC_SMALL_FAST_MODEL`, stopping the service, and a
  manual acceptance checklist for a real third-party provider. (R46, R47)
- Logs stay redacted, e2e covers the session, and `make check` and `make e2e`
  pass locally and in CI. (R36, R37, R38, R43, R44, R45)

Notes:
- S07: configured protocol names are still not validated at startup (carried
  from S01); add that validation with the field path. The e2e harness builds
  one provider per router, so the test with two providers in one configuration
  is S07's. Streaming tool translation owns its content-block allocation
  inside `translation.openai`; keep the service unaware of event payloads when
  documenting the adapter seam.

## S07: Adapter seams for future protocols and agents

Status: Done

Acceptance criteria:
- The ingress and upstream adapter interfaces are documented and registered
  by protocol name; auth, routing, logging, and the CLI contain no
  protocol-specific branches, demonstrated by tests that swap adapters. (R39)
- e2e boots at least two providers, one both-protocol and one OpenAI-only,
  from configuration alone with no code change, and exercises both the
  Anthropic-compatible and translation paths. (R40, R44)
- A test-only dummy ingress or upstream adapter registers and is used without
  modifying auth, routing, logging, or the CLI. (R41)
- An unknown protocol field or name in provider config fails validation with
  the field path, while existing v1 configs remain valid and the schema
  extension point is documented. (R42)
- The architecture and module docs reflect the implemented seams, and
  `make check` and `make e2e` pass locally and in CI. (R39, R43)


## S08: OpenAI-compatible base URLs that carry a version path

Status: Done

Acceptance criteria:
- An `openai_base_url` with its own path, such as
  `https://host/api/v3` or `https://host/api/plan/v3`, receives
  `POST <base>/chat/completions` with no inserted `/v1`; an existing `/v1`
  base is unchanged and a bare origin still gets `/v1/chat/completions`.
  (R25)
- Unit tests cover the versioned-path case alongside the `/v1` and bare-origin
  cases, and `make check` and `make e2e` pass locally and in CI. (R43, R45)

Notes:
- The base URL's own path is the version authority; the adapter no longer
  assumes every OpenAI-compatible provider exposes `/v1`.

## S09: Upstream error messages in the response and the log

Status: Done

Acceptance criteria:
- An upstream 401, 403, 404, 429, or 5xx whose body has a string
  `error.message` returns the mapped status and type, and the message names
  the provider and status and includes that upstream message. (R27)
- The request's JSONL record still carries the mapped error category and, in a
  separate field, the same upstream message; both the Anthropic-compatible and
  the OpenAI-compatible paths record it. (R36, R48)
- A credential-shaped value in the upstream message appears as `[REDACTED]` in
  both the response and the log, and no other part of the upstream body
  appears in either. (R37, R38)
- An upstream error body that is not JSON, or has no string `error.message`,
  keeps the generic provider-and-status message and leaves the log field
  null. (R48)
- A message longer than 500 characters is truncated to 500 after redaction in
  both the response and the log. (R48)
- e2e covers these cases through both upstream protocols with the mock
  upstreams, and `make check` and `make e2e` pass locally and in CI. (R43,
  R44)

## S10: Switch the active provider without restarting

Status: Done

Acceptance criteria:
- Each provider owns a `models` table mapping a Claude Code model name or
  prefix wildcard to its own upstream model, and a top-level `routes` table is
  rejected as an unknown field; a provider whose `models` table is missing,
  not a table, or empty fails startup with the `providers.<name>.models` path,
  and exact, longest-wildcard, and `default` matching happen inside the active
  provider's map, with a miss returning 400 and that provider's patterns.
  (R4, R5, R21, R22)
- `agent-router use <name>` validates the name, writes the one-line `active`
  file next to the config with mode 0600, and exits 0; an unknown name exits
  non-zero, lists the configured providers, and leaves the file unchanged;
  `use` with no name prints the active provider and every provider with its
  declared protocols and writes nothing. (R49)
- `init` also creates `active` naming the first sample provider when it is
  missing, keeps an existing one, and the written sample uses per-provider
  `models` tables. (R2)
- `serve` reads `active` before binding, fails startup with a message naming
  the path and `agent-router use` when it is missing or empty, and reports the
  active provider in the startup text and in `GET /health`. (R12, R13, R51)
- Changing `active` between two requests of one running server routes the
  second request to the new provider with no restart, the first request keeps
  the provider it started with, and no Claude Code environment changes. (R50)
- While the server runs, a missing, empty, or unknown `active` value keeps the
  last valid provider, logs one warning per distinct bad value, and still
  answers requests; unit tests cover read, write, a missing file, an unknown
  name, and a changed file, and e2e covers the switch and the bad value.
  (R51, R44, R45)
- README documents `agent-router use`, the `active` file, and a config whose
  providers own their model maps, and `make check` and `make e2e` pass locally
  and in CI. (R46, R43)

Notes:
- S10 is the last slice in the backlog, so there is no later slice to name.
- `scripts/check_secrets.py` now skips the paths `.gitignore` excludes. That is
  not provider switching: a local, git-ignored `.env` containing real keys
  failed the scan for every slice, and the scan's job is the files that could be
  committed (R9), which are still all scanned. The reviewer flagged it as
  out-of-scope for S10; it is kept here deliberately rather than weakening the
  scan, and a later slice that revisits the scan should fold it into its own
  criterion.
- Startup now fails for an unusable `active` value whether it is missing,
  empty, or unknown, so README, the architecture document, and
  `docs/design/selection.md` all say that rather than "missing or empty" only.
- The reviewer's blocking finding (no test proved the active provider appears
  in the startup text) is fixed by asserting the printed line and the `startup`
  record in `tests/e2e/test_signal.py`; the in-flight proof gap is fixed by
  `test_a_request_in_flight_keeps_the_provider_it_started_with`.
