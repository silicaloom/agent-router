# Adapters module

Decisions inside `agent_router.adapters`, within the approved architecture.
This file is not gated.

- **Canonical request shape.** `CanonicalRequest` carries the original ingress
  JSON, the client model name, the streaming flag, an optional upstream model,
  and the protocol headers the ingress selected. The original body is kept
  because both paths need its content; the added fields are routing metadata,
  not a second copy, so the service reads them and translators read the body.
  `upstream_model`
  starts as `None` and is set after routing with `with_upstream_model`, since
  a route is the only place that names the provider's model (R22, R24,
  ADR 0002). The ingress adapter selects only protocol headers
  (`anthropic-version`, `anthropic-beta`); authentication and unrelated client
  headers never enter the canonical request (R26).
- **Upstream result.** `UpstreamResult` carries the upstream HTTP status, the
  decoded JSON object, and the `Usage` the adapter extracted. Protocol-specific
  decoding stays in the upstream adapter; the service maps the status and asks
  the ingress adapter to encode the body, so the service never parses a
  provider protocol.
- **Stream events.** A successful stream returns `UpstreamStream`: the status,
  an async iterator of `SseEvent` (an event name and decoded data), and a
  mutable `Usage`. The upstream adapter decodes the provider's wire protocol
  into these events; the ingress adapter re-encodes them for the client. The
  service forwards events one at a time and reads `Usage` after the iterator
  ends, so the request log carries the final token counts without the service
  inspecting an event's payload.
- **Token counts.** `count_tokens` is an upstream operation of its own rather
  than a flag on `send`, because one protocol answers the request and another
  may answer it locally. The service chooses only the adapter, never the
  protocol name.
- **Ingress encoding.** `encode_count_tokens` and `encode_stream` are the
  ingress counterparts of `encode_message`; each returns the client's wire
  shape, keeping protocol shapes out of the service.
- **Registry lifetime.** The registry is process-local and in memory. Built-in
  adapters are registered by `service.create_app`, so a test or a future
  protocol can register an adapter without importing the concrete modules.
  Registration of the same name replaces the previous adapter, which lets a
  test substitute a fake upstream after app creation.
- **Protocol preference.** `select_upstream` returns a protocol name, not an
  adapter: the service needs the name for the request log, and the registry
  lookup stays in one place. A provider with `anthropic_base_url` always
  selects `anthropic`, even when `openai_base_url` is also present (R23).
- **Pass-through responses.** The Anthropic ingress `encode_message` returns
  the decoded body unchanged. That keeps the upstream response body unrewritten
  as R24 requires; an ingress for a different client protocol will build its
  own response there.
