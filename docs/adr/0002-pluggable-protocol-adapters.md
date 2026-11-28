# 0002: Isolate ingress and upstream protocols behind registered adapters

## Context

v1 accepts Anthropic Messages requests and sends them to third-party providers
that expose an Anthropic-compatible API, an OpenAI-compatible API, or both. The
requirements also demand that future official provider APIs and other agents
such as Codex can be added without reworking authentication, routing, logging,
or the CLI. The options were:

- **Direct conditionals in one service module**: fastest to start, but every
  future protocol would edit the request pipeline, auth, and error paths.
- **Adapter modules with a registry**: a canonical internal request/response
  model, one interface for ingress and one for upstreams, and registration by
  protocol name. More indirection now, but one seam for future protocols.
- **Third-party plugin entry points**: maximum extensibility, but adds
  packaging and discovery concerns that v1 does not need.

## Decision

Separate protocol knowledge into adapter modules behind explicit interfaces:

- An ingress adapter parses an incoming request into a canonical request and
  encodes a canonical response or event stream back to its client protocol.
- An upstream adapter takes a canonical request and returns a canonical
  result, streaming or not, translating when its protocol differs from the
  ingress protocol.
- A registry maps protocol names to adapters, holds the preference order used
  when a provider supports several protocols, and lets `serve` validate that
  every configured provider protocol is registered; unknown names fail
  startup.

The canonical request keeps the original ingress JSON for pass-through plus a
normalized view for translation. Authentication, routing, logging, errors, and
the CLI operate only on canonical data and never branch on a protocol name.

## Consequences

- Adding a provider that uses an existing protocol is a config-only change.
- Adding a new protocol is one adapter module plus one registration; it must
  not modify existing adapters, auth, routing, logging, or the CLI, and a
  test-only dummy adapter proves the seam.
- The canonical model is a shared contract. If a future agent uses semantics
  the model cannot express, extending it is a deliberate, tested change rather
  than an ad-hoc condition in the pipeline.
- Adapter indirection costs one function call per request; the proxy is
  I/O-bound, so the cost is irrelevant compared with network latency.
