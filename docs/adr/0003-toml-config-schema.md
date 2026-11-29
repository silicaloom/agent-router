# 0003: Use a TOML config with explicit per-protocol endpoints

## Context

The configuration is a user-facing contract and must express: server binding,
third-party providers that may support an Anthropic-compatible endpoint, an
OpenAI-compatible endpoint, or both, their API keys (literal or `${ENV_VAR}`),
model routes with exact and prefix-wildcard matching, and logging. It must be
readable, safe to keep at 0600, and extensible when future protocols arrive.
The options were:

- **YAML or JSON**: more familiar to some users, but adds a dependency and
  weaker comment support (JSON) or a larger parser surface (YAML).
- **TOML with a generic `type` field**: one provider type per entry, which
  forces a provider that supports both protocols to be declared twice and
  hides which endpoint is preferred.
- **TOML with explicit per-protocol endpoint fields**: `anthropic_base_url`
  and/or `openai_base_url` on one provider. The presence of a field states
  capability and the Anthropic-compatible one is preferred by rule.

## Decision

Use TOML parsed by `tomllib`, validated into frozen dataclasses by an explicit
validator. A provider has `api_key`, at least one of `anthropic_base_url` and
`openai_base_url`, and a `models` table keyed by exact model name or a
trailing-`*` prefix wildcard, with the reserved `default` key, mapping to that
provider's own upstream model. There is no top-level route table. API keys
accept literals or `${ENV_VAR}` references. Unknown fields are errors, and
errors name the field path without echoing values.

Base URLs are API roots: a trailing `/v1` is optional and normalized, and the
router appends the versioned path exactly once.

## Consequences

- A provider that supports both protocols is one entry, and the preference is
  unambiguous.
- A model mapping cannot name a provider other than its own, so the active
  provider alone decides which upstream serves a request (ADR 0004); the
  mapping and the endpoint it belongs to are declared together.
- A future protocol adds an optional endpoint field and adapter name without
  changing existing files; unknown protocol names still fail clearly.
- Because unknown fields are errors, every schema extension is a visible,
  documented change. That is intentional: a typo in a security-sensitive config
  should not be silently ignored.
- TOML gives comments and native arrays/tables without an extra dependency,
  but it cannot express every nested shape as compactly as YAML; the config is
  small enough that this does not matter.
