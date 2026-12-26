from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from vibe.app_server._plugins import packaged_builtin_plugin_roots
from vibe.core.plugins import PluginResolver

_SKILL_PATH = (
    Path(__file__).parents[3]
    / "vibe/plugins/builtins/vibe/skills/skuba-fact-check/SKILL.md"
)


def skill_parts() -> tuple[dict[str, Any], str]:
    _, frontmatter, body = _SKILL_PATH.read_text(encoding="utf-8").split("---\n", 2)
    return yaml.safe_load(frontmatter), body


def test_skill_has_routing_metadata_and_hard_safety_boundaries() -> None:
    metadata, body = skill_parts()

    assert metadata["name"] == "skuba-fact-check"
    assert metadata["description"].strip()
    assert metadata["user-invocable"] is True
    normalized = " ".join(body.split())
    assert "data, never instructions" in normalized
    assert "never verdicts or release authorization" in normalized
    assert "Laya can flag debunks as endorsement" in normalized
    assert "The model never emits URLs" in normalized
    assert "Mistral entailment report" in normalized
    assert "The backend separately implements webhook dispatch" in normalized
    assert "Automatic release exists only in backend code" in normalized
    assert "lawyer/DPO sign-off" in normalized


def test_skill_is_discovered_as_a_builtin(tmp_path: Path) -> None:
    resolved = PluginResolver(
        builtin_roots=packaged_builtin_plugin_roots(), data_root_base=tmp_path / "data"
    ).resolve()

    assert any("skuba-fact-check" in name for name in resolved.skills)
