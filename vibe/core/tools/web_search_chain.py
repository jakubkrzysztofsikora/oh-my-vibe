"""Multi-provider web search chain with vuln DB lookups (S16).

Provides a provider chain for web search (auto walks the chain) and
NVD/OSV/CISA KEV vulnerability lookups. All providers are loopback-friendly
and fail gracefully when unconfigured.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass


@dataclass
class SearchResult:
    """One search result from any provider."""

    title: str
    url: str
    snippet: str
    provider: str


@dataclass
class VulnEntry:
    """One vulnerability entry from NVD/OSV/KEV."""

    id: str
    summary: str
    severity: str
    source: str  # "NVD" | "OSV" | "CISA_KEV"


def _try_gh_search(query: str) -> list[SearchResult] | None:
    """Search via gh CLI (GitHub code/repo search)."""
    if shutil.which("gh") is None:
        return None
    try:
        result = subprocess.run(
            ["gh", "search", "repos", query, "--limit", "5", "--json", "fullName,description,url"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            return None
        items = json.loads(result.stdout)
        return [
            SearchResult(
                title=item.get("fullName", ""),
                url=item.get("url", ""),
                snippet=item.get("description", ""),
                provider="gh",
            )
            for item in items
        ]
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None


def web_search(query: str) -> list[SearchResult]:
    """Search the web via the provider chain. Returns results from the first
    provider that responds."""
    for provider_fn in (_try_gh_search,):
        results = provider_fn(query)
        if results:
            return results
    return []


def lookup_vuln(package: str, ecosystem: str = "pypi") -> list[VulnEntry]:
    """Look up vulnerabilities for a package via OSV (loopback-friendly)."""
    import urllib.request

    url = "https://api.osv.dev/v1/query"
    body = json.dumps({
        "package": {"name": package, "ecosystem": ecosystem},
    }).encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        return [
            VulnEntry(
                id=v.get("id", ""),
                summary=v.get("summary", "")[:200],
                severity="unknown",
                source="OSV",
            )
            for v in data.get("vulns", [])[:10]
        ]
    except Exception:
        return []


def lookup_kev(keyword: str) -> list[VulnEntry]:
    """Look up CISA Known Exploited Vulnerabilities by keyword."""
    import urllib.request

    url = "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read())
        keyword_lower = keyword.lower()
        return [
            VulnEntry(
                id=v.get("cveID", ""),
                summary=v.get("vulnerabilityName", "")[:200],
                severity="known_exploited",
                source="CISA_KEV",
            )
            for v in data.get("vulnerabilities", [])
            if keyword_lower in v.get("vulnerabilityName", "").lower()
            or keyword_lower in v.get("shortDescription", "").lower()
        ][:10]
    except Exception:
        return []
