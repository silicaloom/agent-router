# CLI module

Decisions inside `agent_router.cli`, within the approved architecture. This
file is not gated.

- **Default paths.** `~/.agent-router/` is computed at call time, not import
  time, so tests and a changed `HOME` see the right directory. `init` writes
  `config.toml` and `token`; `serve` reads them unless `--config` names a
  different config file. The token path stays the default one even with
  `--config`, so control of the credential is not tied to the config location.
- **`init` preservation.** `--force` replaces only the config file. The token
  file is always preserved when it exists, because regenerating it would
  invalidate every Claude Code environment that already has the old value
  (R2, R3). Both files are created 0600 and the directory 0700; an existing
  directory's mode is left alone.
- **Sample config.** The written sample is live TOML, not a commented-out
  block: it declares one Anthropic-compatible-only provider and one
  OpenAI-only provider, uses `${ENV_VAR}` placeholders only, and gives each
  exact route an upstream `model`. It therefore loads as soon as the two
  environment variables exist (R2). The optional `timeout_seconds` and
  `max_body_bytes` fields appear as commented lines with their defaults, so a
  user can find them without changing a working sample (R15).
- **Exit codes.** `--version` and a successful `init` exit 0; a configuration
  or token error prints one redacted `error:` line to stderr and exits 1.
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
  `ANTHROPIC_AUTH_TOKEN` (R12). No provider key appears. The listener URL is
  built by `service.listener_url`, which brackets `::1`, so the health body and
  the printed `ANTHROPIC_BASE_URL` agree and stay valid URLs.
