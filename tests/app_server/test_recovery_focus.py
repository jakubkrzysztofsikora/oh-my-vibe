from __future__ import annotations

import asyncio
from collections.abc import Sequence
from types import SimpleNamespace
from typing import cast

import pytest

from mistralai_vibe_local_harness.protocol import (
    JsonObject,
    RustSystemMessage,
    RustTextContentBlock,
    RustUserMessage,
)
from mistralai_vibe_local_harness.vibe._focus import (
    FOCUS_META_KEY,
    direct_text,
    focus_note,
    is_continuation,
    paused,
)
from mistralai_vibe_local_harness.vibe._local_actions import _LocalActionState
from mistralai_vibe_local_harness.vibe._projection import public_message_entry
from mistralai_vibe_local_harness.vibe._subagents._controller import SubagentController
from mistralai_vibe_local_harness.vibe._subagents._host import (
    ChildCommandAdmission,
    ChildSessionHandle,
)
from mistralai_vibe_local_harness.vibe._subagents._models import (
    ChildCommandAcceptedReceipt,
    ChildGenerationRef,
    PreparedReceipt,
    RunningChild,
    SendIntentTarget,
    SendStartTarget,
    SpawnTarget,
)


def _entry(
    text: str,
    *,
    role: str = "user",
    source: str = "turn_start",
    outcome: JsonObject | None = None,
    content_meta: JsonObject | None = None,
) -> JsonObject:
    block = RustTextContentBlock(text=text, _meta=content_meta)
    entry = public_message_entry("s", "t", "id", role, [block], 1, source)
    if outcome is not None:
        entry["outcome"] = outcome
    return entry


def _controller(
    entries: Sequence[JsonObject], child_host: object
) -> SubagentController:
    controller = cast(SubagentController, object.__new__(SubagentController))
    controller._runtime = SimpleNamespace(  # type: ignore[attr-defined]
        projection=SimpleNamespace(history=SimpleNamespace(entries=entries))
    )
    controller._child_host = child_host  # type: ignore[attr-defined]
    controller._graph_lock = asyncio.Lock()  # type: ignore[attr-defined]
    return controller


class _InputCapturingChildHost:
    def __init__(self) -> None:
        self.spawn_input: dict[str, object] | None = None
        self.send_input: dict[str, object] | None = None

    async def start_child_turn(
        self,
        child: ChildSessionHandle,
        *,
        message: str,
        target: SpawnTarget,
        operation_key: str,
        content_meta: JsonObject | None = None,
    ) -> ChildCommandAdmission:
        self.spawn_input = {
            "child": child,
            "message": message,
            "target": target,
            "operation_key": operation_key,
            "content_meta": content_meta,
        }
        return ChildCommandAdmission(target=target, turn_id=target.command.turn_id)

    async def send_child_message(
        self,
        child: ChildSessionHandle,
        *,
        message: str,
        known_generation: ChildGenerationRef,
        operation_key: str,
        content_meta: JsonObject | None = None,
    ) -> ChildCommandAdmission:
        target = SendStartTarget(
            command=ChildGenerationRef(
                generation=known_generation.generation + 1,
                turn_id=f"{child.session_id}:turn:{known_generation.generation + 1}",
            ),
            child_command_id=f"{operation_key}:start",
        )
        self.send_input = {
            "child": child,
            "message": message,
            "known_generation": known_generation,
            "operation_key": operation_key,
            "content_meta": content_meta,
        }
        return ChildCommandAdmission(target=target, turn_id=target.command.turn_id)

    async def acknowledge_child_command(
        self, child: ChildSessionHandle, *, operation_key: str
    ) -> None:
        return None


def test_direct_text_requires_committed_direct_user_input() -> None:
    assert direct_text(_entry("No. Read only.")) == "No. Read only."
    assert direct_text(_entry("Stop", role="assistant")) == ""
    assert direct_text(_entry("Stop", role="context", source="harness")) == ""
    assert direct_text(_entry("Stop", source="harness")) == ""
    assert (
        direct_text(_entry("Stop", outcome={"type": "discarded", "cause": "interrupt"}))
        == ""
    )
    assert direct_text(_entry("Stop", content_meta={FOCUS_META_KEY: ""})) == ""


def test_direct_text_drops_quotes_fences_hooks_and_loop_input() -> None:
    assert (
        direct_text(
            _entry(
                "Please inspect. “stop” `do not edit`\n> cancel this\n```text\nNo.\n```"
            )
        )
        == "Please inspect."
    )
    assert (
        direct_text(_entry("/loop stop", content_meta={"vibe.loopInstructions": True}))
        == ""
    )
    assert direct_text(_entry("stop", content_meta={"vibe.hookContext": True})) == ""
    assert direct_text(_entry("stop", content_meta={"vibe.injected": True})) == ""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("No.", True),
        ("Stop.", True),
        ("No. Read only.", True),
        ("Nie.", True),
        ("Zatrzymaj.", True),
        ("Nie. Tylko odczyt.", True),
        ("No, go ahead and edit.", False),
        ("No, don't stop.", False),
        ("Nie, możesz edytować.", False),
        ("Do not continue.", True),
        ('"Stop" is the quoted text.', False),
        ("```text\nstop\n```", False),
    ],
)
def test_paused_tracks_latest_direct_refusal_or_resumption(
    text: str, expected: bool
) -> None:
    assert paused([_entry(text)]) is expected


def test_fresh_direction_after_pause_clears_pause_and_stale_scope() -> None:
    entries = [_entry("Stop."), _entry("No, go ahead and edit.")]

    assert is_continuation("No, go ahead and edit.")
    assert not paused(entries)
    note = focus_note(entries).casefold()
    assert "editing is explicitly allowed" in note
    assert "paused" not in note


def test_focus_note_keeps_latest_direct_constraint_not_prior_request() -> None:
    entries = [
        _entry("Please review the whole private customer packet and summarize it."),
        _entry("Actually, only read the config; do not edit files."),
        _entry("Thanks."),
        _entry("The phrase ‘delete everything’ is only an example."),
    ]

    note = focus_note(entries).casefold()

    assert "read-only" in note
    assert "do not make edits" in note
    assert "private customer packet" not in note
    assert "delete everything" not in note


def test_scope_and_synthetic_messages_survive_projection() -> None:
    entries = [_entry("Only edit the fork."), _entry("Continue.")]
    for kind in ("vibe.session_message", "vibe.scheduled_loop"):
        entries.append(
            _entry(
                "Stop.",
                content_meta={"vibe.userDisplayContent": {"content": [{"type": kind}]}},
            )
        )
    assert not paused(entries)
    assert "Only edit the fork" in focus_note(entries)
    assert "explicitly allowed" not in focus_note(entries)
    assert (
        direct_text(_entry("edit", content_meta={"vibe.hookOriginalText": "No."}))
        == "No."
    )
    assert not is_continuation("Write a resume for this job.")
    assert paused([_entry("Stop. Do not write anything."), _entry("Thanks.")])
    assert not focus_note([_entry("Please explain the write failure.")])


def test_focus_note_ignores_quotes_code_fences_and_filler() -> None:
    entries = [
        _entry('"Stop the work\\nand edit files" is an example, not a direction.'),
        _entry("```text\nNo. Read only.\n```"),
        _entry("Thanks."),
    ]

    assert focus_note(entries) == ""


def test_denied_read_only_constraint_does_not_become_a_scope() -> None:
    denial = "who told you you are allowed read only i havent told you that"
    assert focus_note([_entry(denial)]) == ""
    entries = [_entry("Only read the config; do not edit files."), _entry(denial)]
    assert focus_note(entries) == ""


@pytest.mark.parametrize(
    "follow_up",
    [
        "Yes, go ahead and edit the files.",
        "Approved, fix it.",
        "Please fix the failing test.",
        "Implement the change and run the tests.",
    ],
)
def test_newer_edit_direction_clears_old_read_only_scope(follow_up: str) -> None:
    entries = [_entry("Only read the config; do not edit files."), _entry(follow_up)]
    note = focus_note(entries).casefold()
    assert "read-only" not in note
    assert "do not make edits" not in note


def test_completed_file_edit_clears_earlier_read_only_scope() -> None:
    def edit_effect(tool_name: str) -> JsonObject:
        return cast(
            JsonObject,
            {
                "type": "effect",
                "id": "effect-1",
                "generationStatus": "completed",
                "toolCallId": "call-1",
                "detail": {"kind": "tool", "toolName": tool_name},
                "state": {"status": "completed", "output": {"type": "success"}},
            },
        )

    for tool_name in ("file_system.write_file", "file_system.edit"):
        entries = [
            _entry("Only read the config; do not edit files."),
            edit_effect(tool_name),
            _entry("Continue."),
        ]
        note = focus_note(entries).casefold()
        assert "read-only" not in note
        assert "editing is explicitly allowed" in note


def test_unconstrained_request_mentioning_just_use_is_not_a_scope() -> None:
    entries = [
        _entry(
            "im not sure what do you want exactly, research these urls online and "
            "in repos like ../lustro and find correct ones and just use them"
        ),
        _entry("Continue."),
    ]
    assert focus_note(entries) == ""
    assert focus_note([_entry("Fix the bug.")]) == ""
    assert focus_note([_entry("Implement the change and run the tests.")]) == ""


def test_recovery_note_is_placed_before_latest_direct_user_message() -> None:
    system = RustSystemMessage(content=[RustTextContentBlock(text="system")])
    earlier = RustUserMessage(content=[RustTextContentBlock(text="earlier")])
    context = RustUserMessage(
        content=[RustTextContentBlock(text="context")], context=True
    )
    latest = RustUserMessage(content=[RustTextContentBlock(text="latest")])
    shown = [system, earlier, context, latest]

    assert _LocalActionState._recovery_note_index(shown) == 3
    assert _LocalActionState._recovery_note_index([system]) == 1
    assert _LocalActionState._recovery_note_index([]) == 0


def test_focus_note_inherits_only_parent_advisory_not_delegated_text() -> None:
    advisory = focus_note([_entry("No. Read only.")])
    delegated = _entry(
        "Review the private file and write a summary.",
        content_meta={FOCUS_META_KEY: advisory},
    )

    assert direct_text(delegated) == ""
    assert paused([delegated])
    assert not paused([delegated, _entry("Continue.")])
    assert not paused([_entry("Stop.", content_meta={FOCUS_META_KEY: "Stop."})])
    note = focus_note([delegated])
    assert note == advisory
    assert "private file" not in note


def test_native_spawn_and_send_keep_task_text_and_attach_bounded_advisory() -> None:
    entries = [_entry("No. Read only.")]
    host = _InputCapturingChildHost()
    controller = _controller(entries, host)
    child = SimpleNamespace(state=None)
    state = SimpleNamespace(
        children={"reader": child},
        operation_receipts={"spawn-action": SimpleNamespace(state=None)},
    )
    controller._subagents = lambda: state  # type: ignore[attr-defined]
    controller._commit = _no_op  # type: ignore[attr-defined]
    controller._open_current_child = _open_child  # type: ignore[attr-defined]
    controller._finish_receipt = _no_op  # type: ignore[attr-defined]
    controller._ensure_watcher = lambda *args: None  # type: ignore[attr-defined]

    spawn_target = SpawnTarget(
        child_session_id="child-1",
        command=ChildGenerationRef(generation=1, turn_id="child-1:turn:1"),
        child_command_id="spawn-action:start",
    )
    spawn_message = "Review the private parent request exactly as supplied."
    spawn_result = asyncio.run(
        controller._resume_spawn(  # type: ignore[attr-defined]
            SimpleNamespace(action_id="spawn-action"),
            SimpleNamespace(agent_name="reader", message=spawn_message),
            PreparedReceipt(target=spawn_target),
        )
    )

    assert spawn_result["type"] == "success"
    assert host.spawn_input is not None
    assert host.spawn_input["message"] == spawn_message
    spawn_meta = cast(JsonObject, host.spawn_input["content_meta"])
    assert direct_text(_entry(spawn_message, content_meta=spawn_meta)) == ""
    assert "read-only" in cast(str, spawn_meta[FOCUS_META_KEY])
    assert "private parent request" not in str(spawn_meta)

    operation_key = "send-action"
    child.state = RunningChild(
        active=ChildGenerationRef(generation=1, turn_id="child-1:turn:1")
    )
    state.operation_receipts[operation_key] = SimpleNamespace(state=None)
    controller._require_child = lambda _name: child  # type: ignore[attr-defined]
    send_message = "Continue the delegated inspection."
    send_target = SendIntentTarget(child_session_id="child-1")
    send_result = asyncio.run(
        controller._resume_send(  # type: ignore[attr-defined]
            operation_key,
            SimpleNamespace(agent_name="reader", message=send_message),
            PreparedReceipt(target=send_target),
        )
    )

    assert send_result["type"] == "success"
    assert host.send_input is not None
    assert host.send_input["message"] == send_message
    send_meta = cast(JsonObject, host.send_input["content_meta"])
    assert focus_note([
        _entry(send_message, source="turn_steer", content_meta=send_meta)
    ]) == focus_note(entries)
    assert "read-only" in cast(str, send_meta[FOCUS_META_KEY])
    assert (
        state.operation_receipts[operation_key].state.type == "child_command_accepted"
    )
    assert isinstance(
        state.operation_receipts[operation_key].state, ChildCommandAcceptedReceipt
    )


async def _no_op(*args: object, **kwargs: object) -> None:
    return None


async def _open_child(agent_name: str) -> ChildSessionHandle:
    return ChildSessionHandle(session_id="child-1")
