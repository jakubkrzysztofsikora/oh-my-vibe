"""Curated memory tools backend (S9).

Project-scoped, file-backed memory store. The agent curates memories via
``retain`` (save), ``recall`` (search), ``reflect`` (review), and ``learn``
(promote a lesson). Memories are stored as JSON lines under the project's
``.vibe/memory.jsonl`` so they survive compaction and session restarts.

Pluggable backend port: swap ``MemoryStore`` for a remote backend (Hindsight,
Mnemopi) without changing the tool contract.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass
class Memory:
    """One curated memory entry."""

    id: str
    content: str
    category: str  # "fact" | "preference" | "lesson" | "decision"
    created_at: float
    source: str  # "retain" | "learn" | "reflect"
    project: str
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "content": self.content,
            "category": self.category,
            "created_at": self.created_at,
            "source": self.source,
            "project": self.project,
            "tags": self.tags,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Memory:
        return cls(
            id=data["id"],
            content=data["content"],
            category=data.get("category", "fact"),
            created_at=data.get("created_at", 0.0),
            source=data.get("source", "retain"),
            project=data.get("project", ""),
            tags=data.get("tags", []),
        )


class MemoryStore(Protocol):
    """Pluggable memory backend port."""

    def retain(self, memory: Memory) -> None: ...
    def recall(self, query: str, limit: int = 10) -> list[Memory]: ...
    def all(self) -> list[Memory]: ...
    def delete(self, memory_id: str) -> bool: ...


class LocalMemoryStore:
    """File-backed memory store under ``.vibe/memory.jsonl``."""

    def __init__(self, project_root: Path) -> None:
        self._path = project_root / ".vibe" / "memory.jsonl"
        self._project = str(project_root)

    def _load(self) -> list[Memory]:
        if not self._path.is_file():
            return []
        memories: list[Memory] = []
        try:
            for line in self._path.read_text(errors="replace").splitlines():
                line = line.strip()
                if line:
                    memories.append(Memory.from_dict(json.loads(line)))
        except (OSError, json.JSONDecodeError, KeyError):
            pass
        return memories

    def _save(self, memories: list[Memory]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(m.to_dict()) for m in memories]
        self._path.write_text("\n".join(lines) + "\n")

    def retain(self, memory: Memory) -> None:
        memories = self._load()
        memories.append(memory)
        self._save(memories)

    def recall(self, query: str, limit: int = 10) -> list[Memory]:
        query_lower = query.lower()
        matches = [
            m
            for m in self._load()
            if query_lower in m.content.lower()
            or any(query_lower in tag.lower() for tag in m.tags)
        ]
        return matches[-limit:]

    def all(self) -> list[Memory]:
        return self._load()

    def delete(self, memory_id: str) -> bool:
        memories = self._load()
        filtered = [m for m in memories if m.id != memory_id]
        if len(filtered) == len(memories):
            return False
        self._save(filtered)
        return True


def make_memory(
    content: str,
    category: str = "fact",
    source: str = "retain",
    project: str = "",
    tags: list[str] | None = None,
) -> Memory:
    """Create a memory entry with a generated ID."""
    import hashlib

    raw = f"{content}:{time.time()}".encode()
    memory_id = hashlib.sha256(raw).hexdigest()[:16]
    return Memory(
        id=memory_id,
        content=content,
        category=category,
        created_at=time.time(),
        source=source,
        project=project,
        tags=tags or [],
    )
