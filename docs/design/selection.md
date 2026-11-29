# Selection module

Decisions inside `agent_router.selection`, within the approved architecture.
This file is not gated.

- **One state file.** `active` holds one provider name on one line, next to the
  config file and created 0600. It is the only mutable state of a running
  server (ADR 0004). `read(path)` and `write(path, name)` are the whole file
  interface, and `path_for(config)` is the one place that decides where the
  file lives, so `init`, `use`, `serve`, and the service cannot disagree. The
  CLI uses them for `use`, the service uses `Selector.current()` for every
  request, and nothing else touches the file (R49, R50).
- **Validation is the config's job.** `write` validates the name against the
  already-loaded providers, so the command cannot create a value `serve` will
  reject. `read` returns the stripped line and never interprets it; the caller
  looks the name up, so one place decides what a usable provider is (R49).
- **Change detection by `stat`.** `Selector` remembers the file's mtime and
  size and re-reads only when either changed. That is one `stat` per request,
  and it catches a rewrite, a truncation, and a replacement. Two writes inside
  the same timestamp tick are indistinguishable, which a human running `use`
  cannot produce in practice (R50).
- **Last valid provider wins.** `current()` never raises after startup: a
  missing, empty, or unknown value leaves the previous name in effect and adds
  one `warning` record per distinct bad value, so a typo cannot break a running
  session and a repeated bad value cannot flood the log (R51). The distinct
  values are remembered in a small set, cleared whenever a good value is read.
- **Startup is strict.** The first `current()` call, made before the listener
  binds, raises when the file is missing or empty: at that point no previous
  value exists and the operator is still watching the terminal, so a clear
  error naming the path and `agent-router use` is better than a default
  provider (R51).
- **No polling, no threads.** The check happens on the request path, so a
  switch applies to the next request and the process stays single-threaded
  apart from the event loop.
