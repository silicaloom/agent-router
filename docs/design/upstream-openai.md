# OpenAI-compatible upstream module

Decisions inside `agent_router.upstream.openai`, within the approved
architecture. This file is not gated.

- **URL and auth.** The endpoint comes from the provider's
  `openai_chat_completions_url`, so the `/v1` and trailing-slash normalization
  stays in the config module and this adapter never builds a path (R25). The
  only headers are `content-type` and the provider's
  `Authorization: Bearer <api_key>`; the client's token, cookies,
  `anthropic-beta`, and unrelated headers are never forwarded (R26).
- **Translated body.** The adapter translates the request with
  `translation.openai` and translates a successful response back into an
  Anthropic Message before returning `UpstreamResult`. The service and ingress
  therefore see the same shape on both paths, and protocol knowledge stays in
  the adapters (ADR 0002).
- **Non-streaming only.** This slice supports the buffered text path. A
  `stream: true` request is rejected with 400 rather than sent as a buffered
  call that would return the wrong wire shape; the streaming slice replaces
  this rejection with an `UpstreamStream` (deferred, not a v1 omission).
- **Usage.** `translation.openai.response_usage` maps the upstream counts or
  estimates them when the upstream omits `usage`; the adapter puts the same
  numbers in the Anthropic body and in `UpstreamResult.usage`, so the request
  log and the client agree (R33).
- **Token count.** `count_tokens` answers with the local estimate from
  `translation.openai` and makes no HTTP call, because an OpenAI-compatible
  upstream has no token-count endpoint (R19).
- **Failures.** A non-2xx status is decoded and returned for the service to
  map; invalid success JSON is a 502; timeout and connection failures are the
  same 504/502 errors as the Anthropic adapter, naming the provider and URL
  without the key (R28).
