# Adapters module

Decisions inside `agent_router.adapters`, within the approved architecture.
This file is not gated.

- **Canonical request shape.** `CanonicalRequest` carries the original ingress
  JSON, the client model name, the streaming flag, an optional upstream model,
  and the protocol headers the ingress selected. The original body is kept
  because the Anthropic-compatible path forwards it unchanged; normalized
  fields are what the service and future translators read. `upstream_model`
  starts as `None` and is set after routing with `with_upstream_model`, since
  a route is the only place that names the provider's model (R22, R24,
  ADR 0002). The ingress adapter selects only protocol headers
  (`anthropic-version`, `anthropic-beta`); authentication and unrelated client
  headers never enter the canonical request (R26).
- **Upstream result.** `UpstreamResult` carries the upstream HTTP status and
  the decoded JSON object. Protocol-specific decoding stays in the upstream
  adapter; the service maps the status and asks the ingress adapter to encode
  the body, so the service never parses a provider protocol.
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
