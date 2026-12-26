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
- [ ] S6 — model roles. Foundation: `model_roles` config field + `/role <name>` command. Fallback chains, round-robin credentials, path-scoped models, and Prewalk remain.
- [ ] S7 — LSP tool. Foundation: `lsp.py` client (JSON-RPC stdio, server detection, diagnostics/symbols). Full 14-op integration remains. NOT registered as a tool.
- [ ] S8 — DAP debugger tool. Foundation: `dap.py` client (breakpoints, stack traces, stepping). Full 28-op integration remains. NOT registered as a tool.
- [ ] S9 — curated memory tools. Foundation: `memory.py` backend (LocalMemoryStore, pluggable port). Tool registration remains. NOT registered as a tool.
- [ ] S10 — Advisor and Agent Hub. Foundation: `/advisor` toggle + `/hub` roster command. Advisor model integration remains.
- [ ] S11 — `/review` with P0–P3, confidence and verdict. Foundation: `/review` command injects structured review prompt. `/annotate` remains.
- [ ] S12 — time-traveling stream rules. Foundation: `stream_rules.py` engine (remind/abort/rewrite). Stream integration remains.
- [ ] S13 — collab/share/stream/record (relay, link and QR, read-only/read-write, client-side sealed frames). **Blocked pending explicit security design review; opt-in only.**
- [ ] S14 — eval cells. Foundation: `eval_cells.py` (persistent Python kernels with restricted sandbox). Tool re-entry bridge remains. NOT registered as a tool.
- [ ] S15 — browser/computer tools. **Blocked pending explicit security design review and approval gating; opt-in only.**
- [ ] S16 — multi-provider `web_search` plus NVD/OSV/CISA KEV lookups. Foundation: `web_search_chain.py` (gh search, OSV, CISA KEV). Provider chain expansion remains. NOT registered as a tool.
- [x] S17 — config importers for `CLAUDE.md`, `.clinerules`, `.cursor/rules`, and `.github/copilot-instructions.md`, with AGENTS.md trust gating and byte budget. Defer Codex/opencode config layers as a larger ADR-0005 change.
- [x] S18 — symbol presets (unicode/nerd/ascii). Central `ui::symbols` module with preset-aware glyphs, wired to `symbol_preset` config.
- [x] S19 — metadata-driven shell completions (bash/zsh/fish from the live command registry). `omv --completions <shell>` generates scripts.
- [x] S20 — session tree view (`/tree`). Shows current session + child subagents.
- [ ] S21 — internal URL schemes (`pr://`, `issue://`, `agent://`, `conflict://`) inside file tools. Foundation: `url_schemes.py` resolver module. Tool integration remains. NOT integrated into file tools.
- [ ] S22 — setting-gated `security_scan`, `generate_image`, and GitHub tools. Foundation: `security.py` (pattern-based scan, image stub). Tool registration remains. NOT registered as a tool.
- [ ] S23 — plugins marketplace. Foundation: `marketplace.py` client + `/marketplace` command. Provider expansion remains; Mistral remains the default.
- [x] S24 — reasoning-core native sidecar. `reasoning_core_enabled` auto-starts the Mamba-3 scoring sidecar via `rc sidecar --port`. RAM-based model sizing (`reasoning_core_mamba_size`: auto/893m/1.5b, auto picks 1.5b at >=8GB available). Copilot mode (`reasoning_core_copilot_mode`). At most one sidecar per machine; an already-running sidecar is reused. Requires the `reasoning-core` package with the `rc` CLI installed.
- [ ] S25 — hashline edits. Foundation: `hashline.py` module (content-hash anchored edits, stale anchor rejection, atomic all-or-nothing application). Tool registration and TUI integration remain.
- [ ] S26 — Prewalk. Foundation: `prewalk.py` module (plan→fast model handoff at first edit, todo-gated, once per task). TUI command and app-server integration remain.
- [ ] S27 — composer predictions. Full stack: config flag, ghost text rendering, Alt+/ accept keybinding, ModelPredictionProvider. Model endpoint wiring remains.
- [ ] S28 — provider registry. `providers.py` lists 42 known providers (28 frontier API, 3 subscription OAuth, 11 local OpenAI-compatible) with 9 model roles and a default role→model mapping. Venice is wired end to end: `DEFAULT_PROVIDERS` carries it, `DEFAULT_MODELS` carries seven aliases whose IDs were checked against the live catalogue, and a live completion round-trip returned 200. App-server integration for the remaining registry entries and the `enabled_providers` setting remains.
- [ ] S29 — moshi voice backend. Foundation: `moshi_backend.py` module (full-duplex speech-to-speech, MoshiSession, MoshiVoiceBackend). WebSocket connection and TTS factory wiring remain.
- [ ] S30 — herdr integration. Done: plugin updated for omv rename (AGENT=omv, resume commands use omv).

## omp features not yet planned

These omp capabilities have no slice in this plan yet:

- **AST editing** (`ast_edit`/`ast_grep` with preview→accept cards via tree-sitter)
- **In-process search** (ripgrep/glob/find linked into the process, zero fork/exec)
- **60+ providers** (subscription OAuth plans, local OpenAI-compatible)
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
