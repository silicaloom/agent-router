# agent-router

A local API router for coding agents. The first version lets Claude Code use
third-party providers that expose an Anthropic-compatible or an
OpenAI-compatible API: when both are available, requests take the
Anthropic-compatible path unchanged; when only OpenAI-compatible is available,
agent-router translates streaming, tool calls, and system prompts. API keys are
read only from a protected config file or environment variables, and the
repository contains no real secrets.

Requirements: [docs/requirements.md](docs/requirements.md)
