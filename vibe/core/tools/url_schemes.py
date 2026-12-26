"""Internal URL scheme resolution for file tools (S21).

Recognizes ``pr://``, ``issue://``, ``agent://``, and ``conflict://`` schemes
in file tool paths and resolves them to readable content. Schemes are
opt-in: when the corresponding integration is unavailable, the path is
returned unchanged so the tool reports a normal file-not-found error.
"""

from __future__ import annotations

import re
from pathlib import Path

# Matches scheme://rest at the start of a path string.
_SCHEME_RE = re.compile(r"^(pr|issue|agent|conflict)://(.+)$")

# Schemes that are recognized but not yet backed by a resolver.
_KNOWN_SCHEMES = frozenset({"pr", "issue", "agent", "conflict"})


def is_internal_scheme(path: str) -> bool:
    """True when `path` starts with a recognized internal URL scheme."""
    match = _SCHEME_RE.match(path)
    return match is not None and match.group(1) in _KNOWN_SCHEMES


def resolve_internal_scheme(path: str) -> str | None:
    """Resolve an internal URL scheme path to readable text content.

    Returns the resolved content, or None when the scheme is unrecognized
    or the target cannot be resolved. Callers should fall back to treating
    the path as a regular file path when None is returned.
    """
    match = _SCHEME_RE.match(path)
    if match is None:
        return None
    scheme, rest = match.group(1), match.group(2)

    if scheme == "conflict":
        return _resolve_conflict(rest)
    if scheme == "pr":
        return _resolve_pr(rest)
    if scheme == "issue":
        return _resolve_issue(rest)
    if scheme == "agent":
        return _resolve_agent(rest)
    return None


def _resolve_conflict(ref: str) -> str | None:
    """Resolve conflict://N to the conflict markers for conflict N.

    Looks for .git/MERGE_MSG or rebase state in the current repository.
    """
    try:
        git_dir = Path(".git")
        if not git_dir.is_dir():
            return None
        merge_msg = git_dir / "MERGE_MSG"
        if merge_msg.is_file():
            return merge_msg.read_text(errors="replace")
        return None
    except OSError:
        return None


def _resolve_pr(ref: str) -> str | None:
    """Resolve pr://N to PR metadata via the gh CLI when available."""
    import shutil
    import subprocess

    if shutil.which("gh") is None:
        return None
    try:
        result = subprocess.run(
            ["gh", "pr", "view", ref, "--json", "title,body,state,author"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            return result.stdout
        return None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _resolve_issue(ref: str) -> str | None:
    """Resolve issue://N to issue metadata via the gh CLI when available."""
    import shutil
    import subprocess

    if shutil.which("gh") is None:
        return None
    try:
        result = subprocess.run(
            ["gh", "issue", "view", ref, "--json", "title,body,state,author"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            return result.stdout
        return None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _resolve_agent(ref: str) -> str | None:
    """Resolve agent://name to the agent's description from the session."""
    # Agent resolution requires session context; return None for now.
    # A full implementation would look up the agent profile by name.
    return None
