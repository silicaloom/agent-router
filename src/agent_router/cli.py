"""The ``agent-router`` command: ``init``, ``serve``, ``use``, ``--version``."""

from __future__ import annotations

import argparse
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from types import FrameType

import uvicorn

from . import __version__, selection
from .auth import TokenError, generate_token, load_token
from .config import Config, ConfigError, load
from .logging import RequestLog, redact
from .service import create_app, listener_url

SAMPLE_PROVIDER = "example-anthropic"

SAMPLE_CONFIG = """\
# agent-router configuration.
#
# Keep this file mode 0600 and never commit it. API keys may be literals or
# ${ENV_VAR} references; prefer environment variables.
#
# A provider declares each upstream protocol it supports. When a provider
# declares anthropic_base_url, agent-router uses that protocol and forwards
# requests with minimal changes. Otherwise it uses openai_base_url and
# translates the request and response.
#
# Each provider owns its models table, mapping a Claude Code model name or a
# trailing-* prefix wildcard to the model that provider expects. Claude Code's
# model name is never assumed to be the provider's model name, and switching
# the active provider switches these names with it. `default` is the fallback
# key for a model name no other pattern matches.
#
# The active provider is named in the `active` file next to this one. Change it
# with `agent-router use <name>`; a running server picks the change up.

[server]
host = "127.0.0.1"
port = 8787
# Upstream timeout in seconds; a longer request returns 504.
# timeout_seconds = 120
# Request-body limit in bytes; a larger body returns 413 (32 MiB default).
# max_body_bytes = 33554432

[logging]
level = "info"

# A provider that exposes only an Anthropic-compatible endpoint.
[providers.example-anthropic]
api_key = "${EXAMPLE_ANTHROPIC_API_KEY}"
anthropic_base_url = "https://provider.example.com"

[providers.example-anthropic.models]
"claude-sonnet-4-5" = "example-anthropic-model"

# A provider that exposes only an OpenAI-compatible endpoint.
[providers.example-openai]
api_key = "${EXAMPLE_OPENAI_API_KEY}"
openai_base_url = "https://provider.example.com/v1"

[providers.example-openai.models]
"claude-*" = "example-openai-model"
"""


def main(argv: list[str] | None = None) -> int:
    """Run one CLI command and return the process exit code."""
    args = _parser().parse_args(argv)
    if args.command == "init":
        return init(args)
    if args.command == "use":
        return use(args)
    return serve(args)


def init(args: argparse.Namespace) -> int:
    """Create the private config, token, and active files, keeping existing ones."""
    root = Path.home() / ".agent-router"
    config_path = root / "config.toml"
    token_path = root / "token"
    active_path = root / "active"
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if args.force or not config_path.exists():
            config_path.write_text(SAMPLE_CONFIG, encoding="utf-8")
            config_path.chmod(0o600)
            print(f"wrote {config_path}")
        else:
            print(
                f"kept existing {config_path}"
                " (already exists; use --force to overwrite)"
            )
        if not token_path.exists():
            token_path.write_text(f"{generate_token()}\n", encoding="utf-8")
            token_path.chmod(0o600)
            print(f"wrote {token_path}")
        else:
            print(f"kept existing {token_path}")
        if active_path.exists():
            print(f"kept existing {active_path}")
        else:
            selection.write(active_path, SAMPLE_PROVIDER)
            print(f"wrote {active_path}")
    except OSError as error:
        print(f"error: {redact(str(error))}", file=sys.stderr)
        return 1

    print("Next:")
    print(f"  1. Set the environment variables named in {config_path}.")
    print(f"  2. Edit {config_path} for your providers and their model tables.")
    print("  3. Run: agent-router serve")
    print("  4. Run: agent-router use <name> to switch provider while it runs")
    return 0


def use(args: argparse.Namespace) -> int:
    """Report the providers, or make ``args.name`` the active provider."""
    try:
        config = load(_config_path(args.config))
    except ConfigError as error:
        print(f"error: {redact(str(error))}", file=sys.stderr)
        return 1

    active_path = selection.path_for(config)
    if args.name is None:
        _print_providers(config, active_path)
        return 0

    if args.name not in config.providers:
        names = ", ".join(sorted(config.providers))
        print(
            f"error: unknown provider {args.name!r}; configured providers: {names}",
            file=sys.stderr,
        )
        return 1
    try:
        selection.write(active_path, args.name)
    except OSError as error:
        print(f"error: {redact(str(error))}", file=sys.stderr)
        return 1
    print(f"active provider: {args.name}")
    return 0


def serve(args: argparse.Namespace) -> int:
    """Load the config, token, and active provider, then run the ASGI server."""
    config_path = _config_path(args.config)
    token_path = Path.home() / ".agent-router" / "token"

    try:
        config = load(config_path)
        token = load_token(token_path)
    except (ConfigError, TokenError) as error:
        print(f"error: {redact(str(error))}", file=sys.stderr)
        return 1

    try:
        logger = RequestLog(config.logging.path, config.logging.level)
    except OSError as error:
        print(
            f"error: {redact(f'{config.logging.path}: {error}')}",
            file=sys.stderr,
        )
        return 1

    try:
        app = create_app(config, token, logger)
    except (ConfigError, selection.SelectionError) as error:
        logger.close()
        print(f"error: {redact(str(error))}", file=sys.stderr)
        return 1
    active = app.state.selector.current()

    listener = listener_url(config)
    print(f"agent-router {__version__} listening on {listener}", flush=True)
    print(f"active provider: {active}", flush=True)
    print(f"ANTHROPIC_BASE_URL={listener}", flush=True)
    print(f"ANTHROPIC_AUTH_TOKEN={token}", flush=True)
    print(f"config: {config_path}", flush=True)
    print(f"log: {config.logging.path}", flush=True)
    logger.event("startup", version=__version__, listener=listener, active=active)

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=config.host,
            port=config.port,
            log_level=config.logging.level,
            access_log=False,
        )
    )
    # Uvicorn restores the handlers from before ``run`` and then re-raises the
    # signal it caught. A handler that only asks for a graceful stop turns that
    # re-raise into a normal return, so the process exits 0 (R14).
    previous_handlers = {
        number: signal.signal(number, _graceful_stop(server))
        for number in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        server.run()
    finally:
        for number, handler in previous_handlers.items():
            signal.signal(number, handler)
        logger.event("shutdown")
        logger.close()
    return 0


def _config_path(given: Path | None) -> Path:
    return given if given is not None else Path.home() / ".agent-router/config.toml"


def _print_providers(config: Config, active_path: Path) -> None:
    current = selection.read(active_path)
    print(f"active provider: {current or '(none)'}")
    for name, provider in config.providers.items():
        protocols = ", ".join(sorted(provider.base_urls))
        print(f"{name}: {protocols}")


def _graceful_stop(server: uvicorn.Server) -> Callable[[int, FrameType | None], None]:
    def stop(signum: int, frame: FrameType | None) -> None:
        server.should_exit = True

    return stop


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-router",
        description="Route coding-agent API requests to third-party providers.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    init_parser = commands.add_parser(
        "init", help="create the private config, token, and active files"
    )
    init_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing config file (the token and active file are kept)",
    )

    serve_parser = commands.add_parser(
        "serve", help="load the config and run the local server"
    )
    serve_parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="config file path (default: ~/.agent-router/config.toml)",
    )

    use_parser = commands.add_parser(
        "use", help="show the providers, or switch the active one"
    )
    use_parser.add_argument(
        "name",
        nargs="?",
        default=None,
        help="provider to make active (default: report the active provider)",
    )
    use_parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="config file path (default: ~/.agent-router/config.toml)",
    )
    return parser
