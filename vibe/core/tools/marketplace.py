"""Plugins marketplace client (S23).

Browse and install plugins from local or remote marketplaces. Mistral
remains the default provider; marketplace plugins are opt-in.

Marketplace format: a JSON index at a well-known URL or local path listing
available plugins with their metadata and install sources.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass
class MarketplacePlugin:
    """One plugin listing from a marketplace index."""

    name: str
    description: str
    version: str
    source: str  # URL or local path to the plugin package
    author: str = ""
    tags: list[str] | None = None


def fetch_marketplace_index(url: str) -> list[MarketplacePlugin]:
    """Fetch and parse a marketplace index from a URL or local path."""
    try:
        if url.startswith("http://") or url.startswith("https://"):
            with urllib.request.urlopen(url, timeout=10) as resp:
                data = json.loads(resp.read())
        else:
            data = json.loads(Path(url).read_text())
    except Exception:
        return []
    plugins: list[MarketplacePlugin] = []
    for entry in data.get("plugins", []):
        try:
            plugins.append(
                MarketplacePlugin(
                    name=entry["name"],
                    description=entry.get("description", ""),
                    version=entry.get("version", "0.0.0"),
                    source=entry["source"],
                    author=entry.get("author", ""),
                    tags=entry.get("tags"),
                )
            )
        except KeyError:
            continue
    return plugins


def format_marketplace(plugins: list[MarketplacePlugin]) -> str:
    """Format marketplace listings as readable text."""
    if not plugins:
        return "No plugins found in marketplace."
    lines = [f"Marketplace — {len(plugins)} plugin(s):\n"]
    for p in plugins:
        tags = f" [{', '.join(p.tags)}]" if p.tags else ""
        lines.append(
            f"  {p.name} v{p.version} by {p.author or 'unknown'}{tags}\n"
            f"    {p.description}\n"
            f"    Source: {p.source}\n"
        )
    return "\n".join(lines)
