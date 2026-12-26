"""Advisor review: a second model reads each finished turn and returns notes.

The advisor is omp's continuous-review role: after a turn settles, a separate
model checks the agent's reply for wrong claims, missing verification and
risks, and returns severity-styled notes (``nit`` / ``concern`` / ``blocker``)
that the client renders in the transcript. It runs on its own utility model
(``[utility_models] advisor``), so it never loads the session's own model.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import re
from typing import Literal

from vibe.app_server._prompt_suggestions import (
    _chosen_or_fast,
    build_suggestion_input,
    suggestion_request,
)
from vibe.app_server._utility_call_context import UtilityCallContext
from vibe.app_server.models import PublicHistoryEntry
from vibe.app_server.protocol import AdvisorNote
from vibe.core.config import ModelConfig, UtilityFeature
from vibe.core.llm.utility_completion import (
    ensure_utility_models_probed,
    run_utility_completion,
    select_utility_model,
)
from vibe.observability.logging import logger

SYSTEM_PROMPT = (
    "You are the advisor reviewing the agent's last turn in a coding session. "
    "You get the user's recent messages and the agent's last reply.\n\n"
    "Check the reply for: wrong or unverified claims, work the agent said it "
    "did but did not show, skipped tests or checks, security or data-loss "
    "risks, and whether it actually answered what the user asked.\n\n"
    "Reply with one note per line, each starting with a severity word and a "
    "colon: NIT: for style or minor improvements, CONCERN: for things that "
    "should be checked before proceeding, BLOCKER: for wrong or dangerous "
    "claims that must stop the work. Reply with exactly NONE when the turn "
    "was correct, verified and complete. Never praise, never summarize, never "
    "invent issues. At most 3 notes, each under 25 words.\n\n"
    "Examples of valid replies:\n"
    "NIT: consider renaming x to count\n"
    "CONCERN: the agent said the tests pass but ran none\n"
    "BLOCKER: the agent deleted files without confirmation\n"
    "NONE"
)

MAX_NOTES = 3
TOTAL_TIMEOUT_SECONDS = 20.0
MAX_TOKENS = 220
MAX_TOKENS_WITH_REASONING = 1024

_NOTE_RE = re.compile(r"^\s*(nit|concern|blocker)\s*[:：-]\s*(.+?)\s*$", re.IGNORECASE)
_NONE_RE = re.compile(
    r"^\s*(none|no notes|no issues|nothing to (flag|report)|n/?a)\b[.!]?\s*$",
    re.IGNORECASE,
)
_EMPTY_NOTE_RE = re.compile(r"^\s*(nit|concern|blocker)\s*[:：-]\s*$", re.IGNORECASE)
# A reply that ignores the requested format is still a review; cap it so one
# rambling answer cannot flood the transcript.
MAX_FALLBACK_CHARS = 280

_SEVERITIES: dict[str, Literal["nit", "concern", "blocker"]] = {
    "nit": "nit",
    "concern": "concern",
    "blocker": "blocker",
}


def parse_notes(text: str | None) -> list[AdvisorNote]:
    """Parse the advisor's reply into notes.

    A reply that follows the format yields its severity notes. A reply that
    ignores the format is kept as one ``concern`` note so the review stays
    visible, unless it clearly says there is nothing to flag.
    """
    if not text:
        return []
    notes: list[AdvisorNote] = []
    for line in text.splitlines():
        match = _NOTE_RE.match(line)
        if match is None:
            continue
        body = match.group(2).strip()
        if not body:
            continue
        notes.append(
            AdvisorNote(severity=_SEVERITIES[match.group(1).lower()], text=body)
        )
        if len(notes) >= MAX_NOTES:
            break
    if notes:
        return notes
    stripped = " ".join(text.split())
    if not stripped or _NONE_RE.match(stripped) or _EMPTY_NOTE_RE.match(stripped):
        return []
    return [AdvisorNote(severity="concern", text=stripped[:MAX_FALLBACK_CHARS])]


def _max_tokens_for(model: ModelConfig) -> int:
    """A reasoning model spends tokens on thinking before any visible text."""
    return MAX_TOKENS if "off" in model.thinking_levels else MAX_TOKENS_WITH_REASONING


class AdvisorReviewer:
    """Review a finished turn with a second model and return severity notes."""

    def __init__(self, context_getter: Callable[[], UtilityCallContext]) -> None:
        self._context_getter = context_getter

    async def review(
        self, entries: Sequence[PublicHistoryEntry], *, from_session_start: bool
    ) -> list[AdvisorNote]:
        suggestion_input = build_suggestion_input(
            entries, from_session_start=from_session_start
        )
        if suggestion_input is None:
            return []
        context = self._context_getter()
        try:
            async with asyncio.timeout(TOTAL_TIMEOUT_SECONDS):
                await ensure_utility_models_probed(
                    context.config,
                    features=(UtilityFeature.ADVISOR,),
                    credentials=context.credentials,
                    http_transport_pool=context.http_transport_pool,
                    launch_context=context.launch_context,
                    completion_backend=context.completion_backend,
                )
                model, provider = select_utility_model(
                    context.config,
                    feature=UtilityFeature.ADVISOR,
                    credentials=context.credentials,
                )
                # Like prompt suggestions, an unconfigured deployment only
                # reviews when a known-cheap fast model is available.
                if not _chosen_or_fast(
                    context.config, model, feature=UtilityFeature.ADVISOR
                ):
                    return []
                thinking_off = "off" in model.thinking_levels
                text = await run_utility_completion(
                    config=context.config,
                    system_prompt=SYSTEM_PROMPT,
                    user_content=suggestion_request(suggestion_input),
                    max_tokens=_max_tokens_for(model),
                    request_timeout_seconds=TOTAL_TIMEOUT_SECONDS,
                    retry_budget_seconds=0,
                    feature=UtilityFeature.ADVISOR,
                    skip_if_no_key=True,
                    launch_context=context.launch_context,
                    session_id=context.session_id,
                    telemetry=context.telemetry,
                    credentials=context.credentials,
                    fixed_model=(model, provider),
                    thinking="off" if thinking_off else None,
                    http_transport_pool=context.http_transport_pool,
                    completion_backend=context.completion_backend,
                )
        except TimeoutError:
            logger.warning("Advisor review timed out")
            return []
        except Exception:
            logger.warning("Advisor review failed", exc_info=True)
            return []
        return parse_notes(text)
