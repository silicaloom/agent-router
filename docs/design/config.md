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
- **Protocol declaration.** A provider names each protocol it exposes with a
  `<protocol>_base_url` field; the prefix is the protocol name and the value is
  the absolute `http` or `https` base URL. Any other key is an unknown-field
  error with its path. The pattern is the schema extension point: a new
  protocol becomes configurable by registering an upstream adapter under its
  name, with no schema change, and an unregistered name fails startup through
  `adapters.validate_protocols` with the `providers.<name>.<protocol>_base_url`
  path (R41, R42).
- **Limits.** `server.timeout_seconds` (default 120) is the per-request
  upstream timeout that produces 504, and `server.max_body_bytes` (default
  32 MiB) is the request-body limit that produces 413. Both are validated at
  startup, so a bad value fails `serve` instead of changing behavior per
  request. A zero or negative value is rejected; a boolean is not a number
  (R15).
- **Model maps belong to the provider.** Each provider has a `models` table
  mapping a Claude Code model pattern to the upstream model it expects. There
  is no top-level `routes` table: a mapping cannot name another provider, so the
  active provider alone decides which upstream serves a request, and switching
  the provider switches the model names with it (R5, R22, ADR 0004).
- **Model patterns.** A key ending in `*` is a prefix wildcard, any other key
  is an exact match, and `default` is reserved for the fallback. A bare `*` is
  rejected at startup with a message pointing at `default`: an empty prefix
  matches every model, so it would duplicate the reserved key and make which
  one wins depend on comparison order (R21).
- **Required upstream model.** Every pattern maps to an explicit upstream
  model; a missing, non-table, or empty `models` table is a startup validation
  error with the `providers.<name>.models` field path. Third-party
  providers—including Anthropic-compatible hosts such as llama.cpp serving a
  DeepSeek model—expect their own model name, not the Claude Code model that
  matched the pattern (R5, R22).
- **Provider requirements.** `api_key` is required. At least one
  `<protocol>_base_url` field is required, and each URL must be an absolute
  `http` or `https` URL with a host. Local providers on loopback are allowed;
  URLs with userinfo or query strings are rejected (R5).
- **Base URL normalization.** Store each protocol URL without a trailing
  slash. The config module stops there: the version and endpoint path belong to
  the protocol's upstream adapter, so a new protocol adds no path rules here
  (R24, R25).
- **Startup validation.** Validate every provider's model map at startup, so a
  malformed map is a startup failure rather than a runtime 400 (R22).
  `service.create_app` registers the built-in adapters and then calls
  `adapters.validate_protocols`, so every configured protocol name has an
  adapter before the server binds.
