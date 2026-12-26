"""Hashline edits — content-hash anchored edit system (omp parity).

Instead of retyping lines in edit operations, the model references lines by
their short content hash. When the file changes and the anchor no longer
matches, the edit is rejected before corruption occurs.

This eliminates whitespace battles and string-not-found loops, and reduces
token usage compared to full-file diffs.

Usage:
    1. Call ``hashline_read`` to get a file with hash anchors per line.
    2. Call ``hashline_edit`` with hash-anchored replacements.
    3. Stale anchors are rejected atomically — all-or-nothing.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class HashlineAnchor:
    """One line with its content hash anchor."""

    line_number: int
    hash: str  # 8-char short hash of the line content
    content: str


def _line_hash(content: str) -> str:
    """Compute the short content hash for a line."""
    return hashlib.sha256(content.encode()).hexdigest()[:8]


def hashline_read(file_path: Path) -> list[HashlineAnchor]:
    """Read a file and return each line with its hash anchor."""
    if not file_path.is_file():
        return []
    try:
        text = file_path.read_text(errors="replace")
    except OSError:
        return []
    anchors: list[HashlineAnchor] = []
    for i, line in enumerate(text.splitlines(), start=1):
        anchors.append(
            HashlineAnchor(
                line_number=i,
                hash=_line_hash(line),
                content=line,
            )
        )
    return anchors


def format_hashline_read(anchors: list[HashlineAnchor]) -> str:
    """Format anchors as 'hash:line_number:content' for model consumption."""
    return "\n".join(
        f"{a.hash}:{a.line_number}:{a.content}" for a in anchors
    )


@dataclass
class HashlineEdit:
    """One hash-anchored edit operation."""

    anchor_hash: str  # The hash of the line to replace
    new_content: str  # The replacement content (empty string = delete)


@dataclass
class HashlineEditResult:
    """Result of applying hashline edits."""

    success: bool
    message: str
    applied: int = 0
    rejected: int = 0


def hashline_edit(
    file_path: Path,
    edits: list[HashlineEdit],
) -> HashlineEditResult:
    """Apply hash-anchored edits to a file atomically.

    All edits must match their anchors. If any anchor is stale, the entire
    operation is rejected — no partial application.
    """
    if not file_path.is_file():
        return HashlineEditResult(
            success=False,
            message=f"File not found: {file_path}",
        )

    try:
        text = file_path.read_text(errors="replace")
    except OSError as e:
        return HashlineEditResult(success=False, message=f"Read error: {e}")

    lines = text.splitlines()

    # Build a map of hash -> line indices for quick lookup.
    hash_to_indices: dict[str, list[int]] = {}
    for idx, line in enumerate(lines):
        h = _line_hash(line)
        hash_to_indices.setdefault(h, []).append(idx)

    # Validate all anchors first (all-or-nothing).
    resolved: list[tuple[int, str]] = []  # (line_index, new_content)
    used_indices: set[int] = set()

    for edit in edits:
        indices = hash_to_indices.get(edit.anchor_hash)
        if not indices:
            return HashlineEditResult(
                success=False,
                message=f"Stale anchor: hash '{edit.anchor_hash}' not found in file. File may have changed.",
                rejected=len(edits),
            )
        # Find an unused index with this hash.
        target_idx = None
        for idx in indices:
            if idx not in used_indices:
                target_idx = idx
                break
        if target_idx is None:
            return HashlineEditResult(
                success=False,
                message=f"Anchor hash '{edit.anchor_hash}' matches multiple lines and all are already edited. Be more specific.",
                rejected=len(edits),
            )
        used_indices.add(target_idx)
        resolved.append((target_idx, edit.new_content))

    # Apply edits (from bottom to top to preserve line numbers).
    resolved.sort(key=lambda x: x[0], reverse=True)
    new_lines = list(lines)
    for idx, new_content in resolved:
        if new_content:
            new_lines[idx] = new_content
        else:
            del new_lines[idx]

    try:
        file_path.write_text("\n".join(new_lines) + "\n")
    except OSError as e:
        return HashlineEditResult(success=False, message=f"Write error: {e}")

    return HashlineEditResult(
        success=True,
        message=f"Applied {len(resolved)} edit(s) to {file_path.name}",
        applied=len(resolved),
    )


def parse_hashline_edits(input_text: str) -> list[HashlineEdit]:
    """Parse hashline edit directives from model output.

    Format: one edit per line as 'HASH:NEW_CONTENT'
    Use 'HASH:' (empty content) to delete a line.
    """
    edits: list[HashlineEdit] = []
    for line in input_text.strip().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":", 1)
        if len(parts) != 2:
            continue
        anchor_hash = parts[0].strip()
        new_content = parts[1]
        if len(anchor_hash) == 8:
            edits.append(HashlineEdit(anchor_hash=anchor_hash, new_content=new_content))
    return edits
