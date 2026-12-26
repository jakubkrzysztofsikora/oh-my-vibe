from __future__ import annotations

AGENTS_MD_FILENAME = "AGENTS.md"
# The most bytes of AGENTS.md docs one read of a file below a project root
# brings in, all docs together: past it, a doc is cut with a note.
AGENTS_MD_MAX_BYTES = 1024 * 1024

# Rival tools' instruction files read alongside AGENTS.md (S17 config importers).
# Same trust gating and byte budget as AGENTS.md.
IMPORTED_INSTRUCTION_FILENAMES: tuple[str, ...] = (
    "CLAUDE.md",
    ".clinerules",
    ".cursor/rules",
    ".github/copilot-instructions.md",
)
