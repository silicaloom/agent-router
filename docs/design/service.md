# Service module

Decisions inside `agent_router.service`, within the approved architecture.
This file is not gated.

- **Order of checks.** Authentication runs before body parsing, route lookup,
  and any upstream call. `Authorization: Bearer` and `x-api-key` are both
  accepted; the comparison is constant-time; a failure returns 401 in the
  Anthropic error envelope (R11).
- **Body limit.** Reject a declared `Content-Length` over 32 MiB before
  reading, and cap streaming reads at the same limit for requests without a
  length. The response is 413 in the Anthropic error envelope (R15).
- **Request lifecycle.** Assign a UUID request id, start a timer, parse JSON,
  parse the canonical request, resolve the route and protocol, call the
  upstream, and stream or render the result. The logger records the final
  status, duration, tokens, provider, and protocol on every path, including
  errors, without reading message bodies for the record (R36).
- **Errors.** All failures, including adapter and upstream failures, render as
  `{"type":"error","error":{"type":..., "message":...}}` with the mapped status.
  The message is passed through `logging.redact`; upstream bodies are redacted
  before being returned (R27, R37).
- **Streaming and cancellation.** Responses use Starlette `StreamingResponse`.
  The upstream `httpx` stream is closed when the client disconnects or the
  generator is cancelled. No whole-response buffering is allowed (R18).
- **Startup text and shutdown.** `serve` prints the listener, the two
  `ANTHROPIC_*` assignment lines, and config/log paths, never an upstream key.
  Uvicorn handles SIGINT/SIGTERM; the CLI waits for shutdown, flushes logs, and
  exits 0 (R12, R14).
- **Health.** `GET /health` is unauthenticated and calls no upstream; it
  returns version, listener, and provider names only (R13).
- **One record per request.** A message request is logged in its handler's
  `finally`. An auth failure is logged by the middleware, because the handler
  is never reached. `/health` and a routing-level 404/405 are logged by their
  own handler or exception handler. Model, provider, and protocol are null on
  the paths that have none, so every request produces exactly one JSONL record
  and no path logs twice (R36).
- **No protocol branch.** Request handling asks the registry for the ingress
  and the selected upstream; the only protocol name in the module is the
  ingress constant. That keeps authentication, routing, and logging free of
  protocol-specific behavior (ADR 0002).
