"""Curated memory tool — project-scoped, file-backed memory store (S9).

The agent curates memories via actions:
- ``retain``: save a new memory
- ``recall``: search memories by query
- ``list``: list all memories
- ``delete``: remove a memory by ID

Memories are stored as JSON lines under the project's ``.vibe/memory.jsonl``
so they survive compaction and session restarts.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from vibe.core.tools.base import BaseTool, BaseToolConfig, BaseToolState, ToolPermission


class MemoryEntry(BaseModel):
    """One curated memory entry."""

    id: str = Field(description="Stable unique identifier for the memory")
    content: str = Field(description="The memory content")
    category: str = Field(
        default="fact",
        description="Category: fact, preference, lesson, or decision",
    )
    created_at: float = Field(default=0.0, description="Unix timestamp when created")
    source: str = Field(default="retain", description="How this memory was created")
    tags: list[str] = Field(default_factory=list, description="Tags for searching")

    def to_dict(self) -> dict:
        return self.model_dump()

    @classmethod
    def from_dict(cls, data: dict) -> MemoryEntry:
        return cls(**data)


class MemoryArgs(BaseModel):
    action: Literal["retain", "recall", "list", "delete"] = Field(
        description="Action: 'retain' to save, 'recall' to search, 'list' to see all, 'delete' to remove"
    )
    content: str | None = Field(
        default=None,
        description="Required for 'retain': the memory content to save",
    )
    query: str | None = Field(
        default=None,
        description="Required for 'recall': search query (matches content and tags)",
    )
    memory_id: str | None = Field(
        default=None,
        description="Required for 'delete': the memory ID to remove",
    )
    category: str = Field(
        default="fact",
        description="For 'retain': category (fact, preference, lesson, decision)",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="For 'retain': tags for searching",
    )
    limit: int = Field(
        default=10,
        ge=1,
        le=50,
        description="For 'recall'/'list': maximum results to return",
    )


class MemoryResult(BaseModel):
    action: str
    message: str
    memories: list[MemoryEntry] = Field(default_factory=list)
    total_count: int = 0


class MemoryConfig(BaseToolConfig):
    permission: ToolPermission = ToolPermission.ALWAYS
    max_memories: int = 1000


class MemoryState(BaseToolState):
    pass


def _memory_path(cwd: Path) -> Path:
    return cwd / ".vibe" / "memory.jsonl"


def _load_memories(cwd: Path) -> list[MemoryEntry]:
    path = _memory_path(cwd)
    if not path.is_file():
        return []
    memories: list[MemoryEntry] = []
    try:
        for line in path.read_text(errors="replace").splitlines():
            line = line.strip()
            if line:
                memories.append(MemoryEntry.from_dict(json.loads(line)))
    except (OSError, json.JSONDecodeError, KeyError):
        pass
    return memories


def _save_memories(cwd: Path, memories: list[MemoryEntry]) -> None:
    path = _memory_path(cwd)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(m.to_dict()) for m in memories]
    path.write_text("\n".join(lines) + "\n")


def _make_memory_id(content: str) -> str:
    raw = f"{content}:{time.time()}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def run_memory(args: MemoryArgs, *, cwd: Path, max_memories: int = 1000) -> MemoryResult:
    """Execute a memory action."""
    memories = _load_memories(cwd)

    if args.action == "retain":
        if not args.content:
            return MemoryResult(
                action="retain",
                message="Error: content is required for retain",
            )
        if len(memories) >= max_memories:
            return MemoryResult(
                action="retain",
                message=f"Error: memory limit ({max_memories}) reached",
            )
        entry = MemoryEntry(
            id=_make_memory_id(args.content),
            content=args.content,
            category=args.category,
            created_at=time.time(),
            source="retain",
            tags=args.tags,
        )
        memories.append(entry)
        _save_memories(cwd, memories)
        return MemoryResult(
            action="retain",
            message=f"Saved memory: {entry.id}",
            memories=[entry],
            total_count=len(memories),
        )

    if args.action == "recall":
        if not args.query:
            return MemoryResult(
                action="recall",
                message="Error: query is required for recall",
            )
        query_lower = args.query.lower()
        matches = [
            m
            for m in memories
            if query_lower in m.content.lower()
            or any(query_lower in tag.lower() for tag in m.tags)
        ]
        results = matches[-args.limit:]
        return MemoryResult(
            action="recall",
            message=f"Found {len(results)} matching memories",
            memories=results,
            total_count=len(memories),
        )

    if args.action == "list":
        results = memories[-args.limit:]
        return MemoryResult(
            action="list",
            message=f"Showing {len(results)} of {len(memories)} memories",
            memories=results,
            total_count=len(memories),
        )

    if args.action == "delete":
        if not args.memory_id:
            return MemoryResult(
                action="delete",
                message="Error: memory_id is required for delete",
            )
        filtered = [m for m in memories if m.id != args.memory_id]
        if len(filtered) == len(memories):
            return MemoryResult(
                action="delete",
                message=f"Error: memory '{args.memory_id}' not found",
                total_count=len(memories),
            )
        _save_memories(cwd, filtered)
        return MemoryResult(
            action="delete",
            message=f"Deleted memory: {args.memory_id}",
            total_count=len(filtered),
        )

    return MemoryResult(action=args.action, message=f"Unknown action: {args.action}")


class Memory(BaseTool[MemoryArgs, MemoryResult, MemoryConfig, MemoryState]):
    """Curated memory tool: retain, recall, list, delete project memories."""

    description = (
        "Curated project memory. Actions: retain (save a fact/preference/lesson), "
        "recall (search memories), list (show all), delete (remove by ID). "
        "Memories persist across sessions in .vibe/memory.jsonl."
    )
