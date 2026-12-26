# Oh My Vibe

```
██████████████████░░
██████████████████░░
████  ██████  ████░░
████    ██    ████░░
████          ████░░
████  ██  ██  ████░░
██      ██      ██░░
██████████████████░░
██████████████████░░
```

Oh My Vibe (`omv`) is a fork of [Mistral Vibe](https://github.com/mistralai/mistral-vibe) that keeps its Mistral-native, safety-first, thin-client architecture — a Rust Ratatui TUI over the Python app server — and adds the useful parts of Oh My Pi (omp): more tools, more commands, more providers, and a smarter composer.

## Get started

On macOS with Apple Silicon, install the latest release:

```bash
curl -fsSL https://github.com/jakubkrzysztofsikora/oh-my-vibe/releases/latest/download/install.sh | sh
```

On any platform with [uv](https://docs.astral.sh/uv/), install straight from a tag:

```bash
uv tool install --force git+https://github.com/jakubkrzysztofsikora/oh-my-vibe@v3.4.3
```

Then, in your project:

```bash
omv
```

`omv --version` prints the version, and `/help` lists every command. Configuration lives in `~/.vibe/config.toml`.

## What this fork adds

- **Yo mode by default.** Sessions start on `auto-approve`; set `default_approval_policy` in `config.toml` to ask before edits again.
- **Parity tools** in the agent's tool surface: `lsp` (diagnostics, symbols), `dap` (breakpoints, stack traces, stepping), `eval_cell` (persistent Python kernels), `web_search_chain` (web search plus OSV and CISA KEV lookups), `security_scan`, `url_scheme` (`pr://`, `issue://`, `agent://`, `conflict://`), `hashline` (content-hash anchored edits) and `memory` (project-scoped curated memory). Each family follows its own setting: `lsp_enabled`, `dap_enabled`, `eval_cells_enabled`, `web_search_providers_enabled`, `security_tools_enabled`, `memory_enabled`.
- **Composer predictions.** After a turn settles, the client asks the app server for the message you are most likely to type next and shows it as ghost text. `Alt+/` accepts it, any other key clears it. Turn it on with `composer_predictions_enabled = true` and pick the model with `[utility_models] prompt_suggestion`.
- **Advisor mode.** `/advisor on` makes a second model review each finished turn and post `nit` / `concern` / `blocker` notes in the transcript; `/advisor` reports the current state and the footer shows an `advisor` segment while it is on. Pick the reviewer with `[utility_models] advisor`.
- **More slash commands**: `/role`, `/tree`, `/review`, `/annotate`, `/advisor`, `/hub`, `/director`, `/prewalk`, `/marketplace` and `/fresh`, on top of the upstream set.
- **Visual upgrades**: 28 built-in themes, symbol presets (`unicode`, `nerd`, `ascii`), colorblind-safe diffs, and a git segment in the status bar.
- **Provider registry**: 69 known providers in three classes and nine model roles (`default`, `smol`, `slow`, `plan`, `commit`, `vision`, `task`, `advisor`, `tiny`). Map roles to model aliases with `model_roles` and switch with `/role <name>`; `enabled_providers` restricts the registry.
- **Reasoning-core sidecar**: with `reasoning_core_enabled` (on by default) `omv` starts the Mamba-3 scoring sidecar via `rc sidecar` when it is not already running, picks the model size from available RAM, and reuses an existing sidecar instead of starting a second one.
- **Moshi voice backend** (`client = "moshi"` on an audio provider) with microphone capture and speaker playback, and a herdr plugin that reports session state.

## Documentation

- [Work with the CLI](https://docs.mistral.ai/vibe/code/cli/work-with-cli)
- [Configuration](https://docs.mistral.ai/vibe/code/cli/configuration)
- [Commands and shortcuts](https://docs.mistral.ai/vibe/code/cli/commands-shortcuts)
- [Safety, approvals and permissions](https://docs.mistral.ai/vibe/code/safety-approvals-permissions)
- [Oh My Pi parity plan and slice status](docs/plans/omp-parity.md)
- [Changelog](CHANGELOG.md)

## Feedback

Bug reports and feature requests are welcome in this repository's issues.

## Data collection and usage

Use of Vibe is subject to Mistral's [Privacy Policy](https://legal.mistral.ai/terms/privacy-policy). Set `enable_telemetry = false` in `config.toml` to turn off telemetry and crash reporting.

## License

Copyright 2025 Mistral AI. Licensed under the [Apache License, Version 2.0](LICENSE).
