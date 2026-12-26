# Oh My Pi parity plan

## Goal

Extend this Oh My Vibe fork with the useful capabilities of Oh My Pi while preserving Vibe's Mistral-native, safety-first, thin-client architecture: a Rust Ratatui TUI over the Python app server (ADR 0002/0016). Work slice-by-slice: implement, run narrow tests, perform an adversarial review, fix findings, run relevant suites, update `CHANGELOG.md`, commit, and mark the slice done here.

## Status

- [x] S1 — plan document (recreated on `vibe/omp-parity-f1be27`; the earlier `ff3ee728` commit was not present).
- [x] S2 — theme catalog expansion. Added `github-light`, `github-dark`, `kanagawa`, `everforest`, `night-owl` (28 total). Verified: 28 unique names, light A→Z then dark A→Z, ACTIVE=13 (dracula), AUTO_RESOLVED=8 (ansi-dark), all 26 RGB themes pass scrollbar WCAG contrast, 21 focused Rust theme/color tests pass, 31 theme golden scenarios pass, 21 SVG goldens + goldens.lock regenerated.
- [x] S3 — magic keywords `ultrathink`/`chillax` (prose-only detection; session-scoped thinking write through `Scope::Session`, never persisted; notice and `user_hints` tip).
- [x] S4 — colorblind-safe diff mode (full-stack config flag: Python model, startup cache, serde-defaulted `StartupConfig` field per ADR 0014; diff additions blue instead of green).
- [x] CLI rename — TUI command renamed from `vibe` to `omv` (pyproject.toml entry point + clap command name).
- [x] S5 — status bar git segment (branch and dirty marker within the `footer_fit` budget).
- [ ] S6 — model roles. `model_roles` config field, `/role <name>` command (Rust reads the map) and a local role→Venice-alias mapping: done. Fallback chains, round-robin credentials and path-scoped models remain.
- [x] S7 — LSP tool. `vibe.lsp` (diagnostics, symbols) registered as a provided tool and gated by `lsp_enabled` (default on); `run_lsp` starts pyright/rust-analyzer/gopls/typescript-language-server when present. The stub's remaining ops (definition, references, hover, rename…) are not implemented.
- [x] S8 — DAP debugger tool. `vibe.dap` (breakpoint, stack, step_over, continue) registered, gated by `dap_enabled` (default on); adapters detected with `detect_adapter`.
- [x] S9 — curated memory tool. `vibe.memory` (retain/recall/list/delete over `<workspace>/.vibe/memory.jsonl`) registered, gated by `memory_enabled` (default on).
- [x] S10 — Advisor and Agent Hub (advisor wired). `/advisor on` makes a second model review each finished turn through `session/advisorReview` (`[utility_models] advisor`, 20 s budget, silent when no advisor or fast model is configured) and posts `advisor · nit|concern|blocker` notes in the transcript; `/advisor` without arguments reports on/off and the footer shows an `advisor` segment while on. `/hub` lists subagents and `/director` toggles, but live steering/revive from the hub is not built.
- [x] S11 — `/review` with P0–P3, confidence and verdict, plus `/annotate` (pinned notes are carried into the next review and cleared).
- [ ] S12 — time-traveling stream rules. Foundation only: `stream_rules.py` engine and `stream_rules_enabled` setting; no stream integration and the setting is not consumed.
- [ ] S13 — collab/share/stream/record (relay, link and QR, read-only/read-write, client-side sealed frames). **Blocked pending explicit security design review; opt-in only.**
- [x] S14 — eval cells. `vibe.eval_cell` (execute/list/reset, persistent Python kernel per session and cell) registered, gated by `eval_cells_enabled` (default on). Tool re-entry bridge remains.
- [ ] S15 — browser/computer tools. **Blocked pending explicit security design review and approval gating; opt-in only.**
- [x] S16 — multi-provider `web_search` plus NVD/OSV/CISA KEV lookups. `vibe.web_search_chain` (search, vuln, kev) registered, gated by `web_search_providers_enabled` (default on).
- [x] S17 — config importers for `CLAUDE.md`, `.clinerules`, `.cursor/rules`, and `.github/copilot-instructions.md`, with AGENTS.md trust gating and byte budget. Defer Codex/opencode config layers as a larger ADR-0005 change.
- [x] S18 — symbol presets (unicode/nerd/ascii). Central `ui::symbols` module with preset-aware glyphs, wired to `symbol_preset` config.
- [x] S19 — metadata-driven shell completions (bash/zsh/fish from the live command registry). `omv --completions <shell>` generates scripts.
- [x] S20 — session tree view (`/tree`). Shows current session + child subagents.
- [x] S21 — internal URL schemes (`pr://`, `issue://`, `agent://`, `conflict://`). Resolver exposed as the `vibe.url_scheme` tool; `read_file` itself does not auto-resolve them.
- [ ] S22 — setting-gated `security_scan`, `generate_image`, and GitHub tools. `vibe.security_scan` registered and gated by `security_tools_enabled` (off by default); `generate_image` stays a stub and the GitHub tool is not built. `security_tools_enabled` is consumed by the tool group.
- [x] S23 — marketplace client and `/marketplace` command exist; `/marketplace` only prints the index it would open. Provider expansion is done in S28; Mistral remains the default.
- [x] S24 — reasoning-core native sidecar. `reasoning_core_enabled` (now default on) auto-starts the Mamba-3 scoring sidecar via `rc sidecar --port`. RAM-based model sizing (`reasoning_core_mamba_size`: auto/893m/1.5b, auto picks 1.5b at >=8GB available). Copilot mode (`reasoning_core_copilot_mode`). At most one sidecar per machine; an already-running sidecar is reused. Requires the `reasoning-core` package with the `rc` CLI installed.
- [x] S25 — hashline edits. `vibe.hashline` (read/edit) registered; stale anchors reject the whole edit.
- [ ] S26 — Prewalk. `prewalk.py` module plus `/prewalk [on|off]` toggle; the app-server handoff at the first edit is not wired.
- [x] S27 — composer predictions. Rust client calls `session/suggestPrompt` after a settled turn, stores the answer as ghost text, Alt+/ accepts and any other key clears. Verified live against a Venice utility model (`[utility_models] prompt_suggestion`): ghost text appears after a settled turn. The 25 s budget covers the probe plus two concurrent completions, and a blank sample casts no vote while a NONE answer still vetoes.
- [x] S28 — provider registry: 69 known providers in `KNOWN_PROVIDERS`, 9 model roles, `enabled_providers` validated against the registry and `resolve_enabled_providers()`, 9 default role→model entries. The registry is informational: a provider still needs a `[[providers]]`/`[[models]]` block to be used.
- [x] S29 — moshi voice backend: backend, `WebSocketMoshiConnection`, factory wiring (`client = "moshi"`), and `MoshiAudioIO` microphone/speaker capture (optional `sounddevice`).
- [x] S30 — herdr integration. Done: plugin updated for omv rename (AGENT=omv, resume commands use omv).

## omp features not yet planned

These omp capabilities have no slice in this plan yet:

- **AST editing** (`ast_edit`/`ast_grep` with preview→accept cards via tree-sitter)
- **In-process search** (ripgrep/glob/find linked into the process, zero fork/exec)
- **Conflict resolution URLs** (`conflict://N` with `@ours`/`@theirs`/`@base`, bulk `conflict://*`)
- **Workspace isolation** (copy-on-write worktrees via apfs/btrfs/zfs/reflink)
- **12 additional URL schemes** (we have 4 of 16: pr, issue, agent, conflict)
- **Named profiles** (~/.omp with XDG support)
- **Custom themes as JSON files**
- **/director mode** (omp's /vibe — persistent worker sessions driven read-only)
- **Voice /live mode** (realtime voice with call panel, 25+ voices)
- **Dictation** (local STT, downloaded once)
- **checkpoint/rewind tools**, **/fresh** command
- **generate_image tool** (Gemini/GPT/xAI image models)
- **github tool** (repo/PR/issues/code search/Actions watch)
- **tts tool**
- **Install methods**: curl|sh, Homebrew, Bun, Nix flake, mise, PowerShell
- **Uninstaller** with --purge

## Existing Vibe capabilities — do not redo

Clickable status bar (cwd click-copies, usage gauge to `/usage`, context gauge to `/context`); model and thinking on the composer border (click to `/model`); `/goal`, scheduled `/loop`, subagents, session resume/rewind/branch (`/rewind`, `/branch`/`/fork`), and worktrees; voice dictation, TTS and narration; about 23 themes with dark/light auto-detection and a `/theme` picker with live preview; MCP, plugins, skills browser and hooks; ACP bridge; headless mode; OS sandbox (ADR 0024); shared app server (ADR 0023); todo tracker, turn summaries, transcript search, vim mode and tmux integration; and a foreign-plugin adapter (`vibe/core/plugins/_foreign.py`) that safely imports OpenCode packages, Kimi skills and declarative MCP servers without evaluating foreign code.

## Decisions

- Skip Stencil's proprietary Tern terminal; build Tern-inspired interaction upgrades inside the Ratatui TUI.
- Skip omp's embedded bash engine and ported coreutils; Vibe's ADR-0024 sandbox direction covers execution safety differently.
- Name omp's `/vibe` director mode `/director` to avoid collision with the Vibe product.
- Keep the thin-client split: new behavior lands as app-server capabilities (ADR 0018), while UI state stays in the client (ADR 0016). Do not rewrite the core in Rust.
- Write a client-e2e scenario and golden first for every user-visible change. Run `make test_rust` and constrained `make test_golden` before pushing. Every commit needs a CHANGELOG entry; update built-in `vibe:vibe` and `vibe-cli:cli` skills in the same change when they describe the behavior.
- S13 and S15 require explicit security review and must be opt-in; flag them to the user rather than implementing silently.

## S17 implementation facts

`HarnessFilesManager.load_project_docs()` returns `(dir, content)` pairs consumed name-agnostically by `app_server/_runtime.py` through `get_agents_md_section()`. The walk is `_collect_agents_md` in `vibe/core/config/harness_files/_harness_manager.py`, using `AGENTS_MD_FILENAME` from `vibe/core/paths/conventions.py`. Lazy subdirectory injection uses `_INSTRUCTION_FILES` in `vibe/app_server/_agents_md_hooks.py`. SDK functions `names_an_instruction_file(command, names)` and `is_instruction_file(path, names)` take names as a parameter, so no SDK change is needed. Apply the same trust gating and `AGENTS_MD_MAX_BYTES` budget as AGENTS.md.

## Verification and sandbox safety

- Check `/sys/fs/cgroup/pids.current` against `pids.max` before process-heavy work. Never run the default E2E_JOBS=10 in a constrained sandbox; use `E2E_JOBS=max(cpu_threads/2-1,1)` (currently 1 on 5 CPUs), or 2 only when capacity and memory allow.
- Never run an unbounded parallel golden run. If fork errors report `Resource temporarily unavailable`, stop all process-spawning work immediately; orphaned zombies cannot be cleaned up safely.
- Use `uv` for Python commands. If the environment requires the documented fallback, keep all stubs and runner files in `/tmp` and never commit them.
- Ask before skipping any pre-commit hook; never use `--no-verify` or otherwise bypass hooks.
- Preserve unrelated work and stage files by path, never `git add -A`.

## S2 approved registry rows

Add exactly five rows to `vibe/cli-rust/src/ui/theme/registry.rs`, preserving light A→Z then dark A→Z ordering: `github-light` before `mistral-light`; `everforest` before `flexoki`; `github-dark` before `gruvbox`; `kanagawa` before `mistral-dark`; and `night-owl` after `monokai` and before `nord`. Use the exact RGB values supplied in the mission prompt. Verify 28 unique names, sorted light and dark lists, all theme unit tests including scrollbar WCAG contrast and color literals, then regenerate and review every affected theme/onboarding golden before running the relevant Rust and golden suites.
