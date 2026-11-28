# OpenAI-compatible upstream module

Decisions inside `agent_router.upstream.openai`, within the approved
architecture. This file is not gated.

- **URL and auth.** Config stores the provider's `openai_base_url` without a
  trailing slash. The base carries the provider's own version segment, so this
  adapter appends only `/chat/completions`; a base with a path such as `/v1` or
  `/api/plan/v3` is used as given, and a bare origin gets
  `/v1/chat/completions` (R25). The only headers are
  `content-type` and the provider's `Authorization: Bearer <api_key>`; the
  client's token, cookies, `anthropic-beta`, and unrelated headers are never
  forwarded (R26).
- **Translated body.** The adapter translates the request with
  `translation.openai` and translates a successful response back into an
  Anthropic Message before returning `UpstreamResult`. The service and ingress
  therefore see the same shape on both paths, and protocol knowledge stays in
  the adapters (ADR 0002).
- **Streaming.** A `stream: true` request opens the response with
  `stream=True` and never reads it as a whole. This module consumes the OpenAI
  SSE framing and the `[DONE]` sentinel, decodes each data frame into a chunk
  object, and passes the chunk iterator to `translation.openai.translate_stream`.
  The returned `UpstreamStream` carries the translated events and the mutable
  usage holder. A wrapper generator owns the response and client, so its
  `finally` closes the translated iterator, the chunk iterator, and the
  upstream connection even when the consumer stops early; a chunk iterator that
  was never started would not run its own cleanup. A non-2xx status is read and
  returned as an ordinary `UpstreamResult` for the service to map (R32, R33).
- **Usage.** `translation.openai.response_usage` maps the upstream counts or
  estimates them when the upstream omits `usage`; `translate_stream` does the
  same while the chunks flow. The adapter puts the same numbers in the
  Anthropic body or events and in `UpstreamResult`/`UpstreamStream.usage`, so
  the request log and the client agree (R33).
- **Token count.** `count_tokens` answers with the local estimate from
  `translation.openai` and makes no HTTP call, because an OpenAI-compatible
  upstream has no token-count endpoint (R19).
- **Upstream error message.** A non-2xx body is decoded by the shared
  `upstream.error_result` into an `UpstreamResult`; when the body has a string
  `error.message`, `errors.upstream_message` carries that value on
  `error_message`, and the rest of the body is ignored. Both protocol adapters
  share that wrapper, so the result shape and the extraction rule change in one
  place. Redaction and the client message stay with the service (R27, R48).
- **Failures.** A non-2xx status is decoded and returned for the service to
  map; invalid success JSON or an invalid stream frame is a 502; timeout and
  connection failures on either path are the same 504/502 errors as the
  Anthropic adapter, naming the provider and URL without the key (R28). A
  failure after the stream has started cannot be remapped to a status; the
  connection ends and the service logs `api_error`, as on the Anthropic path.
