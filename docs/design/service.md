# Service module

Decisions inside `agent_router.service`, within the approved architecture.
This file is not gated.

- **Order of checks.** Authentication runs before body parsing, route lookup,
  and any upstream call. `Authorization: Bearer` and `x-api-key` are both
  accepted; the comparison is constant-time; a failure returns 401 in the
  Anthropic error envelope (R11).
- **Body limit.** Reject a declared `Content-Length` over `server.max_body_bytes`
  (32 MiB by default) before reading, and cap the chunks of requests without a
  length at the same limit. The response is 413 in the Anthropic error
  envelope (R15). The limit is validated at startup like every other field.
- **Active provider.** `create_app` owns one `selection.Selector` and calls
  `current()` once before returning, so a missing or empty `active` file fails
  startup rather than the first request (R51). The same instance serves every
  request, `/health`, and the startup line the CLI prints from
  `app.state.selector`, so the three cannot disagree about which provider is
  active. The handler asks the selector at the start of routing, after
  authentication, so a rejected request never reads the file; the name is
  looked up in the already-loaded providers, so a switch costs one `stat` and
  no config reload (R50).
- **Request lifecycle.** Assign a UUID request id, start a timer, parse JSON,
  parse the canonical request, resolve the active provider, resolve the model
  pattern and protocol, call the upstream, and stream or render the result. The
  same handler serves
  `/v1/messages` and `/v1/messages/count_tokens`; the operation only selects
  the upstream call and the ingress encoder. The logger records the final
  status, matched model pattern, provider, upstream model, streaming flag,
  duration, tokens, error category, and the upstream error message when
  present on every path,
  including errors, without reading message bodies for the record (R36,
  R48). The upstream timeout comes from
  `server.timeout_seconds` (120 by default), not a constant.
- **Errors.** All failures, including adapter and upstream failures, render as
  `{"type":"error","error":{"type":..., "message":...}}` with the mapped status.
  For an upstream non-2xx, the message names the provider and status and
  appends the result's `error_message` when present, capped at 500
  characters after redaction. The same capped value is the record's
  `upstream_message` field, so the response and the log never disagree.
  The whole message passes through `logging.redact`, and no other part of the
  upstream body is returned (R27, R37, R48). A non-2xx status always arrives
  as a buffered `UpstreamResult`, never a stream, so the service narrows on
  that type before reading `error_message`.
- **Streaming and cancellation.** Responses use Starlette `StreamingResponse`,
  which yields each encoded event as the upstream produces it. The upstream
  `httpx` stream is closed when the client disconnects or the generator is
  cancelled. No whole-response buffering is allowed (R18).
- **Logging a stream.** The handler cannot log when it returns a
  `StreamingResponse`; it would record a status and zero tokens before any
  event was sent. Instead `StreamResponse`, a `StreamingResponse` subclass,
  owns the record: its `__call__` writes it in a `finally`, after the last
  event or after a client disconnect, and explicitly closes the upstream event
  iterator so the `httpx` connection is released either way. The usage comes
  from the producer's accumulated holder (R36). That keeps one record per
  request on every path, including a stream the client abandons.
- **Startup text and shutdown.** `serve` prints the listener, the two
  `ANTHROPIC_*` assignment lines, and config/log paths, never an upstream key.
  Uvicorn handles SIGINT/SIGTERM; the CLI waits for shutdown, flushes logs, and
  exits 0 (R12, R14).
- **Health.** `GET /health` is unauthenticated and calls no upstream; it
  returns version, listener, provider names, and the active provider (R13).
  It reads the active name through the same selector, so it reports the same
  value the next request will use and never fails when the file is bad.
- **One record per request.** A buffered request is logged in its handler's
  `finally`; a streamed one by the response generator's `finally`. An auth
  failure is logged by the middleware, because the handler is never reached.
  `/health` and a routing-level 404/405 are logged by their own handler or
  exception handler. Model, route, provider, protocol, and upstream model are
  null on the paths that have none, so every request produces exactly one
  JSONL record and no path logs twice (R36).
- **No protocol branch.** Request handling asks the registry for the ingress
  and the selected upstream; the only protocol name in the module is the
  ingress constant. That keeps authentication, routing, and logging free of
  protocol-specific behavior (ADR 0002).
- **Startup validation.** `create_app` registers the built-in adapters and
  then validates every provider's declared protocols, so an unknown protocol
  name fails before the listener starts. The service still dispatches by
  registry lookup, so a test-only adapter registered under a new protocol name
  is used without any other change (R41, R42).
