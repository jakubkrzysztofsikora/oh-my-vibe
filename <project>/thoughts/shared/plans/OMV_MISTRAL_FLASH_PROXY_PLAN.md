# Per-session OMP → OMV Flash bridge implementation plan

## Context

R1: Expose `omv/mistral-5-flash` to OMP through a session-local Rust OpenAI Chat Completions endpoint. R2: On selection, start one fresh tmux session containing one fresh OMV process in the OMP workspace. R3: Relay each prompt and its output without duplicating history. R4: Close OMV, tmux and the listener with their owning OMP session, never on an idle timer.

## Approach

- [x] **R2 — Use structured OMV transport.** `pyproject.toml:177` routes `omv` to `vibe/cli/launcher.py:58`, which executes the Rust CLI. `docs/programmatic-mode.md:95-126` defines `--agent-socket` as an outbound sandbox/tools connection, not an inbound model API. `vibe/cli-rust/src/headless/session.rs:64-77,111-120,157-177` opens a session and runs one turn. Keep one long-lived worker in tmux instead of invoking `-p` per request, scraping panes or typing prompts through a shell. Pin Flash explicitly: neither the repository search nor the Flash entries in `~/.vibe/config.toml` established that exact alias. Reject unavailable Flash; never silently use the active model.
