# CLI module

Decisions inside `agent_router.cli`, within the approved architecture. This
file is not gated.

- **Default paths.** `~/.agent-router/` is computed at call time, not import
  time, so tests and a changed `HOME` see the right directory. `init` writes
  `config.toml`, `token`, and `active`; `serve` reads them unless `--config`
  names a different config file. The token path stays the default one even with
  `--config`, so control of the credential is not tied to the config location.
  The `active` path follows the *config* file (`<config>.parent / "active"`),
  because it names an entry in that configuration (R49).
- **`use`.** It loads the config first and validates the name against it, so a
  typo exits non-zero with the provider names and never writes the file; a
  valid name is written atomically (one line, mode 0600) and the command exits
  0. `use` without a name only reads: it prints the active provider and each
  configured provider with its declared protocols, so the operator can see the
  choices without opening the config (R49). The command is deliberately a
  writer of state, not a server control: it never talks to `serve`.
- **`init` preservation.** `--force` replaces only the config file. The token
  file is always preserved when it exists, because regenerating it would
  invalidate every Claude Code environment that already has the old value
  (R2, R3). `active` is written only when it is missing, so `init --force`
  does not silently switch the provider back. All three files are created
  0600 and the directory 0700; an existing directory's mode is left alone.
- **Sample config.** The written sample is live TOML, not a commented-out
  block: it declares one Anthropic-compatible-only provider and one
  OpenAI-only provider, uses `${ENV_VAR}` placeholders only, and gives each
  provider a `models` table with the upstream `model` it expects. It therefore
  loads as soon as the two environment variables exist (R2). The `active` file
  it writes names the first sample provider, so a fresh install serves
  immediately. The optional `timeout_seconds` and `max_body_bytes` fields
  appear as commented lines with their defaults, so a user can find them
  without changing a working sample (R15).
- **Exit codes.** `--version`, a successful `init`, and a successful `use` exit
  0; a configuration, token, active-provider, or unknown-provider error prints
  one redacted `error:` line to stderr and exits 1.
  A protocol name that has no adapter is a `ConfigError` from
  `service.create_app`, caught by `serve` and reported the same way, so
  startup validation does not change the CLI's contract. Argument errors are
  argparse's exit 2 with usage (R1, R4, R42).
- **Signals.** Uvicorn's `Server.run` restores the signal handlers from before
  the run and then re-raises the caught signal, which would terminate the
  process with that signal. The CLI installs a handler that only sets
  `server.should_exit` around the run, so the re-raise becomes a normal return
  and the process exits 0 after the log's shutdown record (R14).
- **Startup text.** The lines are printed before `server.run` because the
  configured port is already known; the token is printed deliberately as
  `ANTHROPIC_AUTH_TOKEN` (R12). No provider key appears. One line names the
  active provider, taken from the selector `create_app` built and already
  checked, so the printed line and the first request cannot disagree, and a
  missing file is reported before the listener starts rather than on the first
  request (R12, R51). The listener URL is
  built by `service.listener_url`, which brackets `::1`, so the health body and
  the printed `ANTHROPIC_BASE_URL` agree and stay valid URLs.
