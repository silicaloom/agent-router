# 0004: Switch providers through an active file, not a serve flag

## Context

A person using several third-party providers switches between them often:
the current one is rate limited, slow, or the local machine has become free.
Every provider's key, base URLs, and model names already live in
`~/.agent-router/config.toml`, so the only open question is where the choice of
active provider is stored. The options were:

- **Edit the config and restart `serve`.** What the project did before this
  decision: comment out one provider's route and write another's. It needs a
  text edit, and a restart, for every switch.
- **A `serve --provider <name>` flag.** Explicit and stateless, and almost no
  code. But the flag is a startup argument, so every switch stops the server
  and interrupts a request in flight. Passing the provider definition itself on
  the command line would also put `api_key` into shell history and `ps`.
- **A subcommand that writes an `active` state file.** One more small file and
  a per-request change check; a switch needs no restart.
- **Selecting the provider by the requested model name.** No new state, but
  every Claude Code session then has to restart with a different
  `ANTHROPIC_MODEL`, which is a restart by another route.

## Decision

State the choice in a 0600 file named `active` beside the config, holding one
line: a provider name. `agent-router use <name>` validates the name against the
config and writes the file; `serve` reads it at startup and re-reads it before
each request when its mtime changed, keeping the last valid provider when the
value is missing, empty, or unknown. Provider definitions, including their
model maps, stay in the config, which is still read only at startup.

## Consequences

- Switching never interrupts a running request or a Claude Code session, which
  is the case that motivates switching at all.
- No credential ever reaches a command line, a shell history file, or a process
  listing.
- The process has one piece of mutable state. It is a plain text file that
  `use`, the startup line, and `GET /health` can all report, so it stays
  visible; and a bad value degrades to the previous provider instead of failing
  requests.
- Each request costs one `stat` call, and the mtime granularity means two
  writes inside the same timestamp tick are seen as one change; a switch is a
  human action, so this is not observable in practice.
- Because each provider owns its model map, switching a provider also switches
  the upstream model names. Two providers can therefore use different model
  names for the same Claude Code model, which the earlier top-level route table
  could not express.
