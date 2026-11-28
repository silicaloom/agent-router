# Logging module

Decisions inside `agent_router.logging`, within the approved architecture.
This file is not gated.

- **One record per line, flushed.** Each record is appended with its own
  open/write/flush, under a lock. A crash or a signal cannot lose an already
  written record, and no long-lived file handle has to be closed on shutdown
  (R14, R36). The cost is one open per request, which is negligible beside the
  upstream call.
- **Metadata only.** The record builder accepts caller-supplied fields; the
  service passes only identifiers, status, duration, token counts, and the
  upstream error message allowed by R48. It never reads a message body for the
  record, so bodies, system prompts, and tool data cannot reach the file
  (R36, R37, R48).
- **Upstream error message.** Only the upstream body's string `error.message`
  reaches the record, in the `upstream_message` field separate from the error
  category; the service caps it at 500 characters after `redact`, and a
  missing, non-string, or blank message is null. The rest of the upstream body
  is never read for the record (R37, R48).
- **Redaction order.** Header forms (`Authorization:` and `x-api-key:`) are
  replaced first, then `Bearer` values, then credential-shaped literals
  (`sk-`, `sk-ant-`, `AKIA`, `ghp_`, Slack, Google). Every string field is
  redacted before serialization, and `errors.error_response` calls the same
  `redact`, so the file, stdout/stderr messages, and error bodies share one
  policy (R37).
- **Privacy of the sink.** A directory the logger creates is 0700; an
  existing directory from a custom `logging.path` is left as it is, so a
  user's `~/logs` is not silently chmodded. The log file is tightened to 0600
  on every startup, including a pre-existing permissive file. The level filter
  accepts `debug` through `error`; even `debug` records no sensitive content
  because none is ever passed in (R38).
- **Lifecycle records.** Startup and shutdown are records with an `event`
  field rather than free text. That keeps the file uniformly JSONL and gives
  the release smoke test something deterministic to read (R36).
