"""Tests for the omp-parity tools wired into the app server."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vibe.core.providers import KNOWN_PROVIDERS, resolve_enabled_providers
from vibe.core.tools.builtins.parity import (
    DapArgs,
    EvalCellArgs,
    HashlineArgs,
    HashlineEditArg,
    LspArgs,
    SecurityScanArgs,
    UrlSchemeArgs,
    WebSearchChainArgs,
    run_dap,
    run_eval_cell,
    run_hashline,
    run_lsp,
    run_security_scan,
    run_url_scheme,
    run_web_search_chain,
)
from vibe.core.tools.eval_cells import EvalCellManager


def test_hashline_read_then_edit_round_trips(tmp_path: Path) -> None:
    file_path = tmp_path / "demo.py"
    file_path.write_text("x = 1\nprint(x)\n", encoding="utf-8")

    read = run_hashline(HashlineArgs(action="read", path="demo.py"), cwd=tmp_path)
    assert read.success
    anchor = read.anchors[0].splitlines()[0].split(":")[0]

    edited = run_hashline(
        HashlineArgs(
            action="edit",
            path="demo.py",
            edits=[HashlineEditArg(anchor_hash=anchor, new_content="x = 2")],
        ),
        cwd=tmp_path,
    )

    assert edited.success
    assert edited.applied == 1
    assert file_path.read_text(encoding="utf-8") == "x = 2\nprint(x)\n"


def test_hashline_stale_anchor_rejects_the_whole_edit(tmp_path: Path) -> None:
    file_path = tmp_path / "demo.py"
    file_path.write_text("x = 1\n", encoding="utf-8")

    result = run_hashline(
        HashlineArgs(
            action="edit",
            path="demo.py",
            edits=[HashlineEditArg(anchor_hash="deadbeef", new_content="x = 2")],
        ),
        cwd=tmp_path,
    )

    assert not result.success
    assert result.rejected >= 1
    assert file_path.read_text(encoding="utf-8") == "x = 1\n"


def test_security_scan_reports_and_formats_findings(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text("eval(user_input)\n", encoding="utf-8")

    result = run_security_scan(SecurityScanArgs(paths=["."]), cwd=tmp_path)

    assert result.count >= 1
    assert "Command injection risk" in result.report
    assert any(finding["file"].endswith("bad.py") for finding in result.findings)


def test_eval_cell_keeps_its_namespace_between_calls() -> None:
    cells = EvalCellManager()

    run_eval_cell(EvalCellArgs(action="execute", code="answer = 40"), cells=cells)
    output = run_eval_cell(
        EvalCellArgs(action="execute", code="print(answer + 2)"), cells=cells
    )

    assert output.output.strip() == "42"
    assert run_eval_cell(EvalCellArgs(action="list"), cells=cells).cells == ["default"]
    assert "reset" in run_eval_cell(EvalCellArgs(action="reset"), cells=cells).message
    assert run_eval_cell(EvalCellArgs(action="list"), cells=cells).cells == []


def test_eval_cell_requires_code_to_execute() -> None:
    with pytest.raises(ValueError, match="code is required"):
        run_eval_cell(
            EvalCellArgs(action="execute", code=None), cells=EvalCellManager()
        )


def test_lsp_reports_missing_server_for_an_unknown_language(tmp_path: Path) -> None:
    (tmp_path / "notes.unknownext").write_text("x\n", encoding="utf-8")

    result = run_lsp(LspArgs(action="symbols", path="notes.unknownext"), cwd=tmp_path)

    assert result.message.startswith("No language server available")


def test_dap_reports_missing_adapter_for_an_unknown_language() -> None:
    result = run_dap(DapArgs(action="stack", language="cobol"), cwd=Path.cwd())

    assert result.message.startswith("No debug adapter available")


def test_url_scheme_marks_regular_paths_not_internal(tmp_path: Path) -> None:
    result = run_url_scheme(UrlSchemeArgs(path="src/main.py"), cwd=tmp_path)

    assert result.content is None
    assert "not an internal URL scheme" in result.message


def test_url_scheme_does_not_resolve_a_missing_conflict(tmp_path: Path) -> None:
    result = run_url_scheme(UrlSchemeArgs(path="conflict://9"), cwd=tmp_path)

    assert result.content is None
    assert "could not resolve" in result.message


def test_web_search_chain_actions_call_their_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vibe.core.tools import web_search_chain as chain

    monkeypatch.setattr(
        chain,
        "web_search",
        lambda query: [chain.SearchResult("title", "https://x", "snippet", "gh")],
    )
    monkeypatch.setattr(
        chain,
        "lookup_vuln",
        lambda package, ecosystem="pypi": [
            chain.VulnEntry("OSV-1", "summary", "unknown", "OSV")
        ],
    )
    monkeypatch.setattr(
        chain,
        "lookup_kev",
        lambda keyword: [
            chain.VulnEntry("CVE-1", "summary", "known_exploited", "CISA_KEV")
        ],
    )

    search = run_web_search_chain(WebSearchChainArgs(action="search", query="x"))
    vuln = run_web_search_chain(WebSearchChainArgs(action="vuln", query="requests"))
    kev = run_web_search_chain(WebSearchChainArgs(action="kev", query="kernel"))

    assert search.results[0]["title"] == "title"
    assert vuln.results[0]["id"] == "OSV-1"
    assert kev.results[0]["id"] == "CVE-1"


def test_provider_registry_has_at_least_sixty_known_providers() -> None:
    assert len(KNOWN_PROVIDERS) >= 60
    assert len({provider.id for provider in KNOWN_PROVIDERS}) == len(KNOWN_PROVIDERS)


def test_resolve_enabled_providers_filters_by_id() -> None:
    assert len(resolve_enabled_providers([])) == len(KNOWN_PROVIDERS)

    picked = resolve_enabled_providers(["ollama", "venice", "not-a-provider"])

    assert [provider.id for provider in picked] == ["ollama", "venice"]


def _parity_tool_names(**kwargs: Any) -> list[str]:
    from vibe.app_server._provided_tools import vibe_tool_groups

    groups = vibe_tool_groups(set(), **kwargs)
    return [tool.name for tool in groups[0].tools]


def test_vibe_tool_groups_offer_the_parity_tools() -> None:
    names = _parity_tool_names(security_tools=True)

    for name in (
        "lsp",
        "dap",
        "eval_cell",
        "web_search_chain",
        "security_scan",
        "url_scheme",
        "hashline",
    ):
        assert name in names


def test_vibe_tool_groups_follow_the_feature_flags() -> None:
    names = _parity_tool_names(
        security_tools=False,
        lsp=False,
        dap=False,
        eval_cells=False,
        web_search_chain=False,
    )

    for name in ("security_scan", "lsp", "dap", "eval_cell", "web_search_chain"):
        assert name not in names
    assert "url_scheme" in names
    assert "hashline" in names


def test_moshi_voice_backend_offers_an_audio_io() -> None:
    from vibe.cli.tts.moshi_backend import MoshiConfig, MoshiVoiceBackend

    audio = MoshiVoiceBackend(MoshiConfig()).audio_io()

    assert audio.config.sample_rate == 24000
    assert audio.is_open is False
