# Anthropic upstream module

Decisions inside `agent_router.upstream.anthropic`, within the approved
architecture. This file is not gated.

- **Pass-through payload.** The provider receives the original body with only
  `model` replaced by the route's upstream model, so tools, system prompts,
  `cache_control`, `thinking`, and unknown fields survive untouched (R24). The
  only headers sent are `content-type`, the provider's `x-api-key`, and the
  protocol headers the ingress selected.
- **Streaming.** A streaming request opens the HTTP response with
  `stream=True` and never reads it as a whole. SSE frames are parsed into
  `SseEvent` values as lines arrive; the response and client are closed by the
  iterator's `finally`, which also runs when the consumer stops early, so a
  client disconnect closes the upstream connection. A non-2xx status is read
  and returned as an ordinary `UpstreamResult` for the service to map.
- **Usage.** The parser reads `usage` from `message_start` and `message_delta`
  into the shared `Usage` while the stream flows, so the service can log the
  final token counts. Token counts on the non-streaming body are extracted the
  same way; protocol field names stay in this module (R36).
- **Malformed events.** An SSE frame whose data is not a JSON object is a
  protocol failure and raises `UpstreamError` naming the provider and address.
  The partial response cannot be remapped to a status, so the connection ends
  and the service logs the failure category (R28).
- **Upstream error message.** A non-2xx body is decoded by the shared
  `upstream.error_result` into an `UpstreamResult`; when the body has a string
  `error.message`, `errors.upstream_message` carries that value on
  `error_message` for the service, and the rest of the body is ignored. Both
  protocol adapters share that wrapper, so the result shape and the extraction
  rule change in one place. Redaction and the client message stay with the
  service (R27, R48).
- **Token count.** `count_tokens` posts the same pass-through body to
  `<anthropic_base_url>/v1/messages/count_tokens` through the same helper as
  Messages, so timeout and connection failures have the same 504/502 mapping
  and messages (R19, R28).
- **Base URL.** Config stores the provider's `anthropic_base_url` without a
  trailing slash; this module builds `/v1/messages` or
  `/v1/messages/count_tokens`, adding `/v1` only when the base does not
  already end with it (R24). Path knowledge stays with the protocol adapter.
