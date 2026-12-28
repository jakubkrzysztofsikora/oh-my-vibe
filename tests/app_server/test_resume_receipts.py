from __future__ import annotations

from typing import cast

import pytest

from mistralai_vibe_local_harness.protocol import (
    RustRuntimeBuiltinToolCall,
    RustRuntimeBuiltinToolCallAction,
    RustRuntimeBuiltinToolName,
)
from mistralai_vibe_local_harness.session_protocol import JsonObject
from mistralai_vibe_local_harness.vibe._resume import (
    progress_note,
    repeated_file_action,
)


def _user(text: str, turn_id: str, *, source: str = "turn_start") -> JsonObject:
    return cast(
        JsonObject,
        {
            "type": "message",
            "id": f"user-{turn_id}",
            "turnId": turn_id,
            "generationStatus": "completed",
            "role": "user",
            "source": source,
            "content": [{"type": "text", "text": text}],
        },
    )


def _effect(
    tool_name: str,
    arguments: JsonObject,
    *,
    turn_id: str = "turn-1",
    status: str = "completed",
    call_id: str = "call-1",
) -> JsonObject:
    return cast(
        JsonObject,
        {
            "type": "effect",
            "id": f"effect-{call_id}",
            "turnId": turn_id,
            "generationStatus": "completed",
            "title": tool_name,
            "toolCallId": call_id,
            "detail": {
                "kind": "tool",
                "toolName": tool_name,
                "input": arguments,
                "display": {"success": status == "completed", "message": "settled"},
            },
            "state": {
                "status": status,
                "output": {
                    "type": "success" if status == "completed" else "failure",
                    "content": [
                        {
                            "type": "text",
                            "text": "PRIVATE TOOL OUTPUT MUST NOT BE COPIED",
                        }
                    ],
                },
                "display": {"success": status == "completed", "message": "settled"},
            },
        },
    )


def _action(
    tool_name: RustRuntimeBuiltinToolName,
    arguments: JsonObject,
    *,
    turn_id: str = "turn-current",
) -> RustRuntimeBuiltinToolCallAction:
    return RustRuntimeBuiltinToolCallAction(
        action_id="action-current",
        turn_id=turn_id,
        call_id="call-current",
        call=RustRuntimeBuiltinToolCall(name=tool_name, arguments=arguments),
    )


def _resumed(turn_id: str) -> JsonObject:
    return cast(
        JsonObject,
        {
            "type": "checkpoint",
            "id": "checkpoint-resumed-1",
            "turnId": turn_id,
            "generationStatus": "completed",
            "kind": "resumed",
            "message": "Resumed after a restart",
            "details": {},
        },
    )


def test_progress_note_shows_plan_and_successful_tools_without_raw_output() -> None:
    todos: JsonObject = {
        "action": "write",
        "todos": [
            {
                "id": "one",
                "content": "Inspect the saved session",
                "status": "completed",
            },
            {
                "id": "two",
                "content": "Resume the unfinished step",
                "status": "in_progress",
            },
        ],
    }
    todo_effect = cast(
        JsonObject,
        {
            "type": "effect",
            "id": "todo-effect",
            "generationStatus": "completed",
            "toolCallId": "todo-call",
            "detail": {"kind": "todo", "toolName": "todo.write", "input": todos},
            "state": {
                "status": "completed",
                "output": {"todos": todos["todos"]},
                "display": {"success": True, "message": "Updated todos"},
            },
        },
    )
    entries = [
        _user("continue", "turn-current"),
        _effect(
            "file_system.write_file",
            {"path": "src/main.py", "content": "SECRET FILE CONTENT"},
        ),
        _effect(
            "file_system.bash",
            {"command": "SECRET SHELL ARGUMENT"},
            call_id="shell-call",
        ),
        todo_effect,
    ]

    note = progress_note(entries)

    assert "Inspect the saved session" in note
    assert "completed" in note
    assert "Resume the unfinished step" in note
    assert "file_system.write_file" in note
    assert "file_system.bash" in note
    assert "SECRET FILE CONTENT" not in note
    assert "SECRET SHELL ARGUMENT" not in note
    assert "PRIVATE TOOL OUTPUT MUST NOT BE COPIED" not in note
    assert len(note) <= 2_400


def test_progress_note_includes_recent_failure_and_crash_resume_without_error_body() -> (
    None
):
    entries = [
        _user("continue", "turn-1"),
        _effect(
            "file_system.write_file",
            {"path": "src/main.py", "content": "private"},
            status="failed",
        ),
        _resumed("turn-1"),
    ]

    note = progress_note(entries)

    assert "resum" in note.lower()
    assert "file_system.write_file" in note
    assert "failed" in note.lower()
    assert "PRIVATE TOOL OUTPUT MUST NOT BE COPIED" not in note


def test_progress_note_omits_ordinary_and_paused_requests() -> None:
    ordinary = [_user("Start a fresh implementation", "turn-fresh")]
    paused_request = [
        _user("continue", "turn-continue"),
        _user("Stop here; do not continue", "turn-stop"),
    ]

    assert progress_note(ordinary) == ""
    assert progress_note(paused_request) == ""


def test_progress_note_caps_plan_items_and_cleans_control_characters() -> None:
    todos = [
        {"id": f"todo-{index}", "content": "inspect\n" + "x" * 500, "status": "pending"}
        for index in range(20)
    ]
    todo_effect = cast(
        JsonObject,
        {
            "type": "effect",
            "id": "todo-effect",
            "generationStatus": "completed",
            "toolCallId": "todo-call",
            "detail": {
                "kind": "todo",
                "toolName": "todo.write",
                "input": {"todos": todos},
            },
            "state": {
                "status": "completed",
                "output": {"todos": todos},
                "display": {"success": True, "message": "Updated todos"},
            },
        },
    )

    note = progress_note([_user("continue", "turn-continue"), todo_effect])

    assert len(note) <= 2_400
    assert "inspect x" in note
    assert "inspect\n" not in note


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        (
            "file_system.write_file",
            {"path": "src/main.py", "content": "the same operation"},
        ),
        (
            "file_system.edit",
            {"file_path": "src/main.py", "old_string": "before", "new_string": "after"},
        ),
    ],
)
def test_repeated_file_action_blocks_exact_success_on_continue_across_history(
    tool_name: RustRuntimeBuiltinToolName, arguments: JsonObject
) -> None:
    entries = [
        _user("Write src/main.py", "turn-1"),
        _effect(tool_name, arguments, turn_id="turn-1"),
        cast(
            JsonObject,
            {
                "type": "checkpoint",
                "id": "checkpoint-compaction-1",
                "kind": "compaction",
                "generationStatus": "completed",
                "message": "Context compacted",
            },
        ),
        _user("Check one other thing first", "turn-2"),
        _user("continue", "turn-3"),
    ]

    assert repeated_file_action(entries, _action(tool_name, arguments)) is True


def test_repeated_file_action_does_not_block_fresh_or_changed_work() -> None:
    arguments: JsonObject = {"path": "src/main.py", "content": "same operation"}
    completed = _effect("file_system.write_file", arguments)
    fresh = [completed, _user("Explicitly repeat the same write", "turn-fresh")]
    continued_changed = [completed, _user("continue", "turn-next")]

    assert (
        repeated_file_action(fresh, _action("file_system.write_file", arguments))
        is False
    )
    assert (
        repeated_file_action(
            continued_changed,
            _action(
                "file_system.write_file",
                {"path": "src/main.py", "content": "different operation"},
            ),
        )
        is False
    )
    assert (
        repeated_file_action(
            continued_changed,
            _action(
                "file_system.write_file",
                {"path": "src/other.py", "content": "earlier version"},
            ),
        )
        is False
    )


def test_a_later_different_same_path_effect_supersedes_an_older_receipt() -> None:
    original: JsonObject = {"path": "src/main.py", "content": "old"}
    newer: JsonObject = {"path": "src/main.py", "content": "new"}
    entries = [
        _effect("file_system.write_file", original, turn_id="turn-1"),
        _effect(
            "file_system.write_file", newer, turn_id="turn-2", call_id="call-newer"
        ),
        _user("continue", "turn-3"),
    ]

    assert (
        repeated_file_action(entries, _action("file_system.write_file", original))
        is False
    )


def test_repeated_file_action_allows_retry_after_same_path_failure() -> None:
    arguments: JsonObject = {"path": "src/main.py", "content": "same operation"}
    entries = [
        _effect("file_system.write_file", arguments, turn_id="turn-1"),
        _effect(
            "file_system.write_file",
            arguments,
            turn_id="turn-2",
            status="failed",
            call_id="call-failed",
        ),
        _user("continue", "turn-3"),
    ]

    assert (
        repeated_file_action(entries, _action("file_system.write_file", arguments))
        is False
    )


def test_repeated_file_action_uses_resume_marker_for_crash_recovery() -> None:
    arguments: JsonObject = {"path": "src/main.py", "content": "same operation"}
    entries = [
        _user("Write src/main.py", "turn-1"),
        _resumed("turn-1"),
        _effect("file_system.write_file", arguments, turn_id="turn-1"),
    ]

    assert (
        repeated_file_action(
            entries, _action("file_system.write_file", arguments, turn_id="turn-1")
        )
        is True
    )


def test_progress_note_reports_failure_without_continue() -> None:
    entries = [
        _user("Write src/main.py", "turn-1"),
        _effect(
            "file_system.write_file",
            {"path": "src/main.py", "content": "private"},
            turn_id="turn-1",
            status="failed",
        ),
    ]

    note = progress_note(entries)

    assert "failed" in note.lower()
    assert "PRIVATE TOOL OUTPUT MUST NOT BE COPIED" not in note


def test_repeated_file_action_ignores_uncorrelated_or_failed_effects() -> None:
    arguments: JsonObject = {"path": "src/main.py", "content": "same operation"}
    uncorrelated = _effect("file_system.write_file", arguments)
    uncorrelated.pop("toolCallId")
    uncorrelated["state"] = {"status": "completed", "display": {"success": True}}
    failed = _effect("file_system.write_file", arguments, status="failed")
    entries = [uncorrelated, failed, _user("continue", "turn-next")]
    uncorrelated_only = [uncorrelated, _user("continue", "turn-next")]

    assert (
        repeated_file_action(
            uncorrelated_only, _action("file_system.write_file", arguments)
        )
        is False
    )
    assert (
        repeated_file_action(entries, _action("file_system.write_file", arguments))
        is False
    )
