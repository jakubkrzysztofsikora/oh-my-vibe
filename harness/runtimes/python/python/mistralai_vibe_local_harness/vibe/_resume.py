"""Bounded progress and completed file-action receipts for session resume."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast
import unicodedata

from mistralai_vibe_local_harness.protocol import RustRuntimeBuiltinToolCallAction
from mistralai_vibe_local_harness.session_protocol import JsonObject
from mistralai_vibe_local_harness.vibe._focus import (
    direct_text,
    is_continuation,
    paused,
)
from mistralai_vibe_local_harness.vibe._history import history_scan_backward

_MAX_NOTE_CHARS = 2_400
_MAX_EFFECTS = 5
_MAX_TODOS = 8
_MAX_LABEL_CHARS = 160
_FILE_PATH_KEYS = {"file_system.write_file": "path", "file_system.edit": "file_path"}
_TERMINAL_FAILURES = frozenset({"failed", "skipped", "cancelled"})


def progress_note(entries: Sequence[JsonObject]) -> str:
    """Summarize durable plan and tool progress for a continue, error, or recovery."""
    if paused(entries):
        return ""
    latest_input = _latest_direct_input(entries)
    if latest_input is None:
        return ""
    input_index, input_entry, text = latest_input
    turn_id = input_entry.get("turnId")
    resumed = isinstance(turn_id, str) and _resumed_after(entries, input_index, turn_id)
    failure = (
        _latest_failure_after(entries, input_index, turn_id)
        if isinstance(turn_id, str)
        else None
    )
    if not (is_continuation(text) or resumed or failure is not None):
        return ""

    lines = ["Saved session progress (tool arguments and output are omitted):"]
    if resumed:
        lines.append(
            "This turn resumed after a restart. Check the current state before repeating an action."
        )
    todos = _latest_todos(entries)
    if todos is not None:
        lines.append("TODO state:")
        if not todos:
            lines.append("- (no items)")
        for item in todos[:_MAX_TODOS]:
            label = _safe_text(item[1], _MAX_LABEL_CHARS)
            if label:
                lines.append(f"- [{item[0]}] {label}")
        if len(todos) > _MAX_TODOS:
            lines.append(f"- … plus {len(todos) - _MAX_TODOS} more")

    effects = _recent_successful_effects(entries)
    if effects:
        lines.append("Recent completed tools:")
        lines.extend(f"- {name} — completed" for name in effects)
    if failure is not None:
        name = _effect_tool_name(failure)
        lines.append(
            f"Most recent tool{f' ({name})' if name else ''} failed; "
            "inspect current state before retrying."
        )
    if todos is None and not effects and failure is None and not resumed:
        lines.append("No completed public tool effects or TODO state are recorded.")
    return _bound_note("\n".join(lines))


def repeated_file_action(
    entries: Sequence[JsonObject], action: RustRuntimeBuiltinToolCallAction
) -> bool:
    """Whether a continue/recovery would repeat the latest completed file effect."""
    tool_name = action.call.name
    path_key = _FILE_PATH_KEYS.get(tool_name)
    if path_key is None or paused(entries):
        return False
    path = action.call.arguments.get(path_key)
    if not isinstance(path, str) or not path:
        return False

    if not _is_recovery(entries):
        return False

    for entry in history_scan_backward(entries):
        parts = _effect_parts(entry)
        if parts is None:
            continue
        detail, state = parts
        previous_tool = detail.get("toolName")
        if not isinstance(previous_tool, str):
            continue
        previous_path_key = _FILE_PATH_KEYS.get(previous_tool)
        if previous_path_key is None:
            continue
        previous_input = detail.get("input")
        if (
            not isinstance(previous_input, dict)
            or previous_input.get(previous_path_key) != path
        ):
            continue
        error = state.get("error")
        if isinstance(error, dict) and error.get("code") == "already_completed":
            continue
        return (
            state.get("status") == "completed"
            and previous_tool == tool_name
            and previous_input == action.call.arguments
        )
    return False


def _is_recovery(entries: Sequence[JsonObject]) -> bool:
    latest = _latest_direct_input(entries)
    if latest is None:
        return False
    index, entry, text = latest
    turn_id = entry.get("turnId")
    return is_continuation(text) or (
        isinstance(turn_id, str) and _resumed_after(entries, index, turn_id)
    )


def _latest_direct_input(
    entries: Sequence[JsonObject],
) -> tuple[int, JsonObject, str] | None:
    for index in range(len(entries) - 1, -1, -1):
        entry = entries[index]
        text = direct_text(entry)
        if text.strip():
            return index, entry, text
    return None


def _resumed_after(
    entries: Sequence[JsonObject], input_index: int, turn_id: str
) -> bool:
    return any(
        entries[index].get("type") == "checkpoint"
        and entries[index].get("kind") == "resumed"
        and entries[index].get("turnId") == turn_id
        for index in range(input_index + 1, len(entries))
    )


def _effect_parts(
    entry: JsonObject,
) -> tuple[Mapping[str, object], Mapping[str, object]] | None:
    if (
        entry.get("type") != "effect"
        or entry.get("generationStatus") != "completed"
        or not isinstance(entry.get("toolCallId"), str)
        or not entry["toolCallId"]
    ):
        return None
    detail = entry.get("detail")
    state = entry.get("state")
    if not isinstance(detail, dict) or not isinstance(state, dict):
        return None
    return cast(Mapping[str, object], detail), cast(Mapping[str, object], state)


def _latest_failure_after(
    entries: Sequence[JsonObject], input_index: int, turn_id: str
) -> JsonObject | None:
    for index in range(len(entries) - 1, input_index, -1):
        entry = entries[index]
        parts = _effect_parts(entry)
        if parts is None or entry.get("turnId") != turn_id:
            continue
        _, state = parts
        status = state.get("status")
        if isinstance(status, str) and status in _TERMINAL_FAILURES:
            return entry
        if status == "completed":
            return None
    return None


def _effect_tool_name(entry: JsonObject) -> str | None:
    parts = _effect_parts(entry)
    if parts is None:
        return None
    tool_name = parts[0].get("toolName")
    return (
        _safe_text(tool_name, _MAX_LABEL_CHARS) if isinstance(tool_name, str) else None
    )


def _recent_successful_effects(entries: Sequence[JsonObject]) -> list[str]:
    tools: list[str] = []
    seen_calls: set[str] = set()
    for entry in history_scan_backward(entries):
        parts = _effect_parts(entry)
        if parts is None:
            continue
        detail, state = parts
        if state.get("status") != "completed":
            continue
        tool_name = detail.get("toolName")
        call_id = entry.get("toolCallId")
        if (
            not isinstance(tool_name, str)
            or not tool_name
            or "todo" in tool_name.casefold()
            or not isinstance(call_id, str)
            or call_id in seen_calls
        ):
            continue
        seen_calls.add(call_id)
        tools.append(_safe_text(tool_name, _MAX_LABEL_CHARS))
        if len(tools) == _MAX_EFFECTS:
            break
    return tools


def _latest_todos(entries: Sequence[JsonObject]) -> list[tuple[str, str]] | None:
    for entry in history_scan_backward(entries):
        parts = _effect_parts(entry)
        if parts is None or parts[1].get("status") != "completed":
            continue
        detail, state = parts
        tool_name = detail.get("toolName")
        if detail.get("kind") != "todo" and not (
            isinstance(tool_name, str) and "todo" in tool_name.casefold()
        ):
            continue
        output = state.get("output")
        todos = _extract_todos(output)
        if todos is None:
            todos = _extract_todos(detail.get("input"))
        if todos is not None:
            return [
                (_todo_status(item.get("status")), content)
                for item in todos
                if isinstance(item, dict)
                and isinstance((content := item.get("content")), str)
            ]
    return None


def _extract_todos(value: object) -> list[object] | None:
    if not isinstance(value, dict):
        return None
    todos = value.get("todos")
    if isinstance(todos, list):
        return todos
    for key in ("structured_content", "structuredContent", "result"):
        nested = value.get(key)
        if isinstance(nested, dict) and isinstance(nested.get("todos"), list):
            return cast(list[object], nested["todos"])
    return None


def _todo_status(value: object) -> str:
    if value == "completed":
        return "completed"
    if value == "in_progress":
        return "in progress"
    if value == "cancelled":
        return "cancelled"
    if value == "pending":
        return "pending"
    return "unknown"


def _safe_text(value: str, limit: int) -> str:
    cleaned = "".join(
        " " if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
        for char in value[: limit + 1]
    ).split()
    text = " ".join(cleaned)
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _bound_note(note: str) -> str:
    if len(note) <= _MAX_NOTE_CHARS:
        return note
    return note[: _MAX_NOTE_CHARS - 1].rstrip() + "…"
