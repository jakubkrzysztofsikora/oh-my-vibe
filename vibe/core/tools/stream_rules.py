"""Time-traveling stream rules (S12).

Dormant regex rules that abort the stream mid-token, inject the rule as a
system reminder, and retry from the same point. Injections survive compaction.

Rule format (config ``stream_rules``):
    [stream_rules]
    rules = [
        { pattern = "TODO", action = "remind", reminder = "Address the TODO before continuing." },
    ]

Actions:
    remind  — inject the reminder as a system message and retry from the same point
    abort   — abort the stream entirely
    rewrite — replace the matched text with the rule's ``replacement``
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class RuleAction(StrEnum):
    REMIND = "remind"
    ABORT = "abort"
    REWRITE = "rewrite"


@dataclass
class StreamRule:
    """One dormant stream rule."""

    pattern: str
    action: RuleAction
    reminder: str = ""
    replacement: str = ""

    def compile(self) -> re.Pattern[str]:
        return re.compile(self.pattern)


@dataclass
class RuleMatch:
    """A rule that matched during streaming."""

    rule: StreamRule
    matched_text: str
    position: int


def check_stream_chunk(
    chunk: str,
    rules: list[StreamRule],
    already_fired: set[int],
) -> RuleMatch | None:
    """Check a stream chunk against dormant rules.

    Returns the first matching rule that hasn't already fired, or None.
    ``already_fired`` tracks rule indices that have already triggered this
    turn so a rule fires at most once per turn.
    """
    for idx, rule in enumerate(rules):
        if idx in already_fired:
            continue
        match = rule.compile().search(chunk)
        if match:
            already_fired.add(idx)
            return RuleMatch(
                rule=rule,
                matched_text=match.group(0),
                position=match.start(),
            )
    return None


def apply_rule(match: RuleMatch, chunk: str) -> tuple[str, str | None]:
    """Apply a matched rule to the chunk.

    Returns ``(new_chunk, reminder)``. For ``remind``, the chunk is unchanged
    and the reminder is returned. For ``abort``, the chunk is truncated at the
    match position. For ``rewrite``, the matched text is replaced.
    """
    rule = match.rule
    if rule.action == RuleAction.ABORT:
        return chunk[: match.position], None
    if rule.action == RuleAction.REWRITE:
        new_chunk = (
            chunk[: match.position]
            + rule.replacement
            + chunk[match.position + len(match.matched_text) :]
        )
        return new_chunk, None
    # remind: chunk unchanged, return the reminder
    return chunk, rule.reminder


def parse_rules(config: list[dict]) -> list[StreamRule]:
    """Parse stream rules from config dicts."""
    rules: list[StreamRule] = []
    for entry in config:
        try:
            rules.append(
                StreamRule(
                    pattern=entry["pattern"],
                    action=RuleAction(entry.get("action", "remind")),
                    reminder=entry.get("reminder", ""),
                    replacement=entry.get("replacement", ""),
                )
            )
        except (KeyError, ValueError):
            continue
    return rules
