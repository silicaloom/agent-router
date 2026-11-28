# Config module

Decisions inside `agent_router.config`, within the approved architecture. This
file is not gated.

- **Parsing and validation.** Use stdlib `tomllib` and frozen dataclasses
  validated by an explicit validator rather than pydantic. The validator
  reports `file:field.path` and never includes the offending value, so a bad
  `api_key` cannot leak into an error (R4, R6, R37). Dependencies stay minimal.
- **Environment references.** Expand `${NAME}` after parsing and before
  validation. A missing variable raises an error naming only `NAME`; a
  malformed reference (for example a bare `$NAME`) is an error (R6).
- **Permissions.** Check the config file's mode with `stat`; `auth.load_token`
  checks the token file's mode. Each rejects any group or other
  read/write/execute bit and prints the exact `chmod 600 <path>` command; neither
  changes a mode automatically (R7).
- **Unknown fields.** Unknown keys at any level are validation errors with the
  field path. This catches typos and makes schema extensions deliberate; future
  protocol fields are added to the schema, not silently accepted (R42).
- **Limits.** `server.timeout_seconds` (default 120) is the per-request
  upstream timeout that produces 504, and `server.max_body_bytes` (default
  32 MiB) is the request-body limit that produces 413. Both are validated at
  startup, so a bad value fails `serve` instead of changing behavior per
  request. A zero or negative value is rejected; a boolean is not a number
  (R15).
- **Route patterns.** A key ending in `*` is a prefix wildcard, any other key
  is an exact match, and `default` is reserved for the fallback. A model name
  equal to a reserved key results in a startup error rather than ambiguous
  behavior (R21).
- **Required upstream model.** Every route requires `model`; a missing value is
  a startup validation error. Third-party providers—including
  Anthropic-compatible hosts such as llama.cpp serving a DeepSeek model—expect
  their own model name, not the Claude Code model that selected the route (R5,
  R22).
- **Provider requirements.** `api_key` is required. At least one of
  `anthropic_base_url` and `openai_base_url` is required, and each present URL
  must be an absolute `http` or `https` URL with a host. Local providers on
  loopback are allowed; URLs with userinfo or query strings are rejected (R5).
- **Base URL normalization.** Store URLs without a trailing slash. For the
  Anthropic-compatible protocol, append `/v1/messages` unless the stored path
  already ends with `/v1`, in which case append `/messages`. For the
  OpenAI-compatible protocol, append `/v1/chat/completions` unless the path
  already ends with `/v1`, in which case append `/chat/completions` (R24, R25).
- **Startup validation.** Resolve every route's provider at startup, so an
  unknown provider is a startup failure rather than a runtime 400 (R22).
