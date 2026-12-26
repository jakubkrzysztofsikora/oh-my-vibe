from __future__ import annotations

from itertools import count

import pytest

from mistralai_vibe_local_harness.protocol import RustTextContentBlock
from tests.conftest import build_test_vibe_config
from tests.stubs.fake_utility_completion import FakeUtilityCompletion
from vibe.app_server._advisor import (
    MAX_FALLBACK_CHARS,
    MAX_NOTES,
    MAX_TOKENS,
    MAX_TOKENS_WITH_REASONING,
    SYSTEM_PROMPT,
    AdvisorReviewer,
    _max_tokens_for,
    parse_notes,
)
from vibe.app_server._utility_call_context import UtilityCallContext
from vibe.app_server.models import (
    CommittedGenerationOutcome,
    PublicEntryGenerationStatus,
    PublicHistoryEntry,
    PublicMessageEntry,
    TextContentBlock,
)
from vibe.app_server.protocol import AdvisorNote
from vibe.core.config import ModelConfig, ProviderConfig, VibeConfigSchema
from vibe.core.types import Backend

_IDS = count()


def _message(role: str, text: str) -> PublicMessageEntry:
    return PublicMessageEntry(
        id=f"{role}-{next(_IDS)}",
        session_id="s1",
        turn_id="t1",
        created_at=0,
        updated_at=0,
        generation_status=PublicEntryGenerationStatus.COMPLETED,
        role=role,  # type: ignore[arg-type]
        content=[TextContentBlock(text=text)],
        outcome=CommittedGenerationOutcome(),
        user_display_content=None,
    )


def _user(text: str) -> PublicMessageEntry:
    return _message("user", text)


def _assistant(text: str) -> PublicMessageEntry:
    return _message("assistant", text)


def _config(utility_models: dict[str, str] | None = None) -> VibeConfigSchema:
    """A deployment with no known-cheap fast model, so only an explicit
    ``[utility_models]`` override can enable a utility call.
    """
    return build_test_vibe_config(
        providers=[
            ProviderConfig(
                name="mistral",
                api_base="https://llm.acme.internal/v1",
                api_key_env_var="MISTRAL_API_KEY",
                backend=Backend.MISTRAL,
            )
        ],
        models=[
            ModelConfig(
                name="mistral-vibe-cli-latest", provider="mistral", alias="devstral"
            )
        ],
        active_model="devstral",
        utility_models=utility_models or {},
    )


def _reviewer(config: VibeConfigSchema) -> AdvisorReviewer:
    return AdvisorReviewer(
        lambda: UtilityCallContext(
            config=config,
            session_id="s1",
            launch_context=None,
            telemetry=None,
            credentials=None,
        )
    )


def _system_text(request: object) -> str:
    messages = request.messages  # type: ignore[attr-defined]
    return "".join(
        part.text
        for part in messages[0].content
        if isinstance(part, RustTextContentBlock)
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, []),
        ("", []),
        ("NONE", []),
        ("none", []),
        ("No issues", []),
        ("Nothing to flag.", []),
        ("N/A", []),
        (
            "Looks good to me.",
            [AdvisorNote(severity="concern", text="Looks good to me.")],
        ),
        (
            "Fine, run it and confirm it prints 42.",
            [
                AdvisorNote(
                    severity="concern", text="Fine, run it and confirm it prints 42."
                )
            ],
        ),
        (
            "NIT: rename the variable",
            [AdvisorNote(severity="nit", text="rename the variable")],
        ),
        (
            "concern: no test was run",
            [AdvisorNote(severity="concern", text="no test was run")],
        ),
        (
            "BLOCKER: the fix deletes user data",
            [AdvisorNote(severity="blocker", text="the fix deletes user data")],
        ),
        (
            "NIT：full-width colon",
            [AdvisorNote(severity="nit", text="full-width colon")],
        ),
        ("NIT - dash separator", [AdvisorNote(severity="nit", text="dash separator")]),
        ("NIT:", []),
        ("  BLOCKER:   spaced   ", [AdvisorNote(severity="blocker", text="spaced")]),
    ],
)
def test_parse_notes(text: str | None, expected: list[AdvisorNote]) -> None:
    # Do / Assert
    assert parse_notes(text) == expected


def test_parse_notes_skips_junk_lines() -> None:
    # Do
    notes = parse_notes("Here is my review:\nNIT: one\n- not a note\nCONCERN: two\n")

    # Assert
    assert [(note.severity, note.text) for note in notes] == [
        ("nit", "one"),
        ("concern", "two"),
    ]


def test_a_format_ignoring_reply_becomes_one_capped_concern() -> None:
    # Do
    notes = parse_notes("First line of feedback\nsecond line " + "x" * 400)

    # Assert
    assert len(notes) == 1
    assert notes[0].severity == "concern"
    assert notes[0].text.startswith("First line of feedback second line")
    assert len(notes[0].text) == MAX_FALLBACK_CHARS


def test_a_reasoning_model_gets_a_larger_token_budget() -> None:
    # Do / Assert
    assert _max_tokens_for(
        ModelConfig(name="m", provider="p", thinking_levels=["low", "high"])
    ) == MAX_TOKENS_WITH_REASONING
    assert _max_tokens_for(
        ModelConfig(name="m", provider="p", thinking_levels=["off"])
    ) == MAX_TOKENS


def test_parse_notes_caps_the_review_at_three_notes() -> None:
    # Do
    notes = parse_notes("\n".join(f"NIT: note {index}" for index in range(5)))

    # Assert
    assert len(notes) == MAX_NOTES
    assert [note.text for note in notes] == ["note 0", "note 1", "note 2"]


@pytest.mark.asyncio
async def test_an_advisor_override_enables_the_review_without_a_fast_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Prepare: the active model is not a known-cheap fast model, so only the
    # explicit [utility_models] advisor override may enable the review.
    completion = FakeUtilityCompletion(
        "CONCERN: no test was run\nNIT: rename the helper"
    ).install(monkeypatch)
    entries: list[PublicHistoryEntry] = [_user("fix the bug"), _assistant("Fixed.")]

    # Do
    notes = await _reviewer(_config({"advisor": "active"})).review(
        entries, from_session_start=True
    )

    # Assert
    assert [(note.severity, note.text) for note in notes] == [
        ("concern", "no test was run"),
        ("nit", "rename the helper"),
    ]
    assert len(completion.requests) == 1
    request = completion.requests[0]
    assert _system_text(request) == SYSTEM_PROMPT
    assert request.metadata is not None
    assert request.metadata["call_type"] == "secondary_call"
    assert request.metadata["session_id"] == "s1"


@pytest.mark.asyncio
async def test_a_reply_that_ignores_the_format_still_reaches_the_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Prepare
    FakeUtilityCompletion("Fine, run it and confirm it prints 42.").install(monkeypatch)

    # Do
    notes = await _reviewer(_config({"advisor": "active"})).review(
        [_user("change it"), _assistant("Changed.")], from_session_start=True
    )

    # Assert
    assert [(note.severity, note.text) for note in notes] == [
        ("concern", "Fine, run it and confirm it prints 42.")
    ]


@pytest.mark.asyncio
async def test_review_stays_silent_without_an_advisor_model_or_a_fast_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Prepare
    completion = FakeUtilityCompletion("NIT: must never be requested").install(
        monkeypatch
    )

    # Do
    notes = await _reviewer(_config()).review(
        [_user("fix the bug"), _assistant("Fixed.")], from_session_start=True
    )

    # Assert
    assert notes == []
    assert all(
        _system_text(request) != SYSTEM_PROMPT for request in completion.requests
    )


@pytest.mark.asyncio
async def test_review_swallows_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    # Prepare
    FakeUtilityCompletion(error=RuntimeError("provider down")).install(monkeypatch)

    # Do
    notes = await _reviewer(_config({"advisor": "active"})).review(
        [_user("fix the bug"), _assistant("Fixed.")], from_session_start=True
    )

    # Assert
    assert notes == []


@pytest.mark.asyncio
async def test_review_without_a_finished_turn_makes_no_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Prepare
    completion = FakeUtilityCompletion("NIT: must never be requested").install(
        monkeypatch
    )

    # Do
    notes = await _reviewer(_config({"advisor": "active"})).review(
        [], from_session_start=True
    )

    # Assert
    assert notes == []
    assert completion.requests == []
