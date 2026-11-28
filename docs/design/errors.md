# Errors module

Decisions inside `agent_router.errors`, within the approved architecture.
This file is not gated.

- **One readable field.** `upstream_message` returns an upstream error body's
  string `error.message` and nothing else, so both upstream adapters share one
  rule and the service never reads a provider body itself (R48). The body must
  hold a JSON object `error` with a string `message`; anything else is `None`.
- **Blank counts as absent.** A `message` that is empty or only whitespace is
  treated as no message. Otherwise it would append a bare colon to the client
  error and store an empty field for nothing; the client keeps the generic
  provider-and-status text and the log field stays null (R48).
- **Redaction stays with the service.** Extraction is raw. The service applies
  `logging.redact` and the 500-character cap once and uses the same value in
  the response and the log, and `error_response` redacts the whole message
  again as its standing contract, so the file, the printed errors, and the
  client body share one policy (R37, R48).
