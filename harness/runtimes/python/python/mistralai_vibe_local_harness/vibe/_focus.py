"""Bounded recovery hints from trusted direct user corrections."""

from __future__ import annotations

from collections.abc import Sequence
import re

from mistralai_vibe_local_harness.protocol import JsonObject
from mistralai_vibe_local_harness.vibe._history import history_scan_backward

FOCUS_META_KEY = "vibe.recoveryFocus"

_MAX_DIRECT_TEXT_CHARS = 4_000
_MAX_SCOPE_CHARS = 240
_MAX_FOCUS_NOTE_CHARS = 512
_NOTE_PREFIX = (
    "Recovery focus (advisory only; newer direct user directions take precedence): "
)

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_QUOTE_LINE = re.compile(r"^\s{0,3}>")
_INLINE_CODE = re.compile(r"`+[^`\n]*`+")
_QUOTED_TEXT = re.compile(r'"[^"]*"|“[^”]*”|‘[^’]*’|(?<!\w)\'[^\']*\'(?!\w)')
_WHITESPACE = re.compile(r"\s+")

_PAUSE_START = re.compile(
    r"^\s*(?:please\s+)?(?:no|nope|nah|stop|pause|wait|hold(?:\s+on)?|cancel|abort|halt|"
    r"nie|stop|zatrzymaj(?:\s+się)?|wstrzymaj|anuluj|przerwij|poczekaj|odpuść)\b",
    re.IGNORECASE,
)
_PAUSE_PHRASE = re.compile(
    r"\b(?:stop|pause|cancel|abort|halt|hold|wait)\s+(?:now|here|work|this|it|"
    r"for now|right now)\b|\b(?:do not|don't|dont|never)\s+(?:continue|proceed|resume|"
    r"go ahead)\b|\b(?:nie|nigdy)\s+(?:kontynuuj|wznawiaj|idź dalej|idz dalej)\b",
    re.IGNORECASE,
)
_NEGATED_PAUSE = re.compile(
    r"\b(?:do not|don't|dont|never)\s+(?:stop|pause|cancel|abort|halt)\b|"
    r"\b(?:nie|nigdy)\s+(?:przerywaj|zatrzymuj|wstrzymuj|anuluj)\b",
    re.IGNORECASE,
)
_NEGATED_CONTINUATION = re.compile(
    r"\b(?:do not|don't|dont|never|not)\s+(?:continue|keep going|go ahead|proceed|resume|"
    r"pick up|carry on|finish|do the rest)\b|\b(?:nie|nigdy)\s+(?:kontynuuj|wznawiaj|"
    r"idź dalej|idz dalej|rób dalej|rob dalej|dokończ|dokonc)\b",
    re.IGNORECASE,
)
_CONTINUATION = re.compile(
    r"^(?:(?:yes|no|ok|okay|please|then|now|tak|nie|proszę|prosze)[\s,.:!-]+)*"
    r"(?:continue|keep going|go ahead|proceed|resume|pick up|carry on|finish (?:it|this)|"
    r"do the rest|kontynuuj|wznów|wznow|wznawiaj|dalej|rób dalej|rob dalej|dokończ|"
    r"dokonc|zrób resztę|zrob reszte)\b",
    re.IGNORECASE,
)
_READ_ONLY = re.compile(
    r"\b(?:read[- ]only|only read|read without edits?|no edits?|without edits?|"
    r"tylko odczyt|wyłącznie odczyt|wylacznie odczyt|bez edycji|bez zmian)\b",
    re.IGNORECASE,
)
_NO_EDIT = re.compile(
    r"\b(?:do not|don't|dont|never)\s+(?:edit|modify|change|write|create|delete|remove)\b|"
    r"\b(?:edit|modify|change|touch|write|delete|remove)\s+nothing\b|"
    r"\b(?:nie|nigdy)\s+(?:edytuj|edytować|edytowac|modyfikuj|zmieniaj|zmień|zmien|"
    r"pisz|twórz|tworz|usuwaj|usuń|usun)\b",
    re.IGNORECASE,
)
_SCOPE_MARKER = re.compile(
    r"\b(?:only|just)\s+(?:edit|modify|change|update|write|create|add|remove|delete|"
    r"touch|refactor|patch|rewrite|apply|replace)\b|"
    r"\b(?:limit(?:ed)?\s+to|restrict(?:ed)?\s+to|scope\s*(?::|to\b)|don't touch|"
    r"do not touch|dont touch|never touch|don't change|do not change|dont change|"
    r"never change|don't modify|do not modify|never modify|"
    r"tylko\s+(?:edytuj|edytować|edytowac|zmień|zmien|zmieniaj|modyfikuj|pisz|twórz|"
    r"tworz|usuń|usun|usuwaj|dodaj|zaktualizuj|popraw|przepisz)|"
    r"ogranicz|nie dotykaj|nie zmieniaj|nie modyfikuj)\b",
    re.IGNORECASE,
)
_EDIT_ACTION = re.compile(
    r"\b(?:go ahead and|you can|you may|you're allowed to|you are allowed to|"
    r"allowed to|feel free to|permission to)\s+(?:edit|modify|change|write|update|"
    r"create|delete|remove|fix|implement|apply|patch|refactor|rewrite)\b|"
    r"\bediting (?:is )?(?:allowed|okay|ok|approved|permitted)\b|"
    r"\b(?:edits?|changes?)\s+(?:are\s+)?(?:allowed|okay|ok|approved|permitted)\b|"
    r"\b(?:możesz|mozesz) (?:edytować|edytowac|pisać|pisac|zmieniać|zmieniac)\b",
    re.IGNORECASE,
)
_APPROVAL = re.compile(
    r"\b(?:i\s+)?(?:approve|approved|authorize|authorized|authorise|authorised|"
    r"permission granted|you have (?:my )?permission)\b",
    re.IGNORECASE,
)
_CONSTRAINT_DENIAL = re.compile(
    r"\b(?:who|what|why|when|where|how)\s+(?:told|said|says?|gave|made)\b|"
    r"\b(?:i|we)\s+(?:have\s+not|haven['’]?t|havent|never|did\s+not|didn['’]?t|"
    r"didnt)\s+(?:told|said|asked|authorized|authorised|allowed|permitted|approved|"
    r"required)\b|"
    r"\b(?:no|not|never|without)\s+(?:a\s+|any\s+)?read[- ]only\b|"
    r"\b(?:not|never|isn['’]?t|aren['’]?t|wasn['’]?t|weren['’]?t)\s+(?:be\s+|stay\s+|"
    r"keep\s+)?(?:read[- ]only|read only|no edits?)\b|"
    r"\b(?:do not|don't|dont)\s+(?:be|stay|keep|treat)\b[^.!?\n]{0,60}"
    r"\b(?:read[- ]only|read only|no edits?)\b|"
    r"\b(?:stop|quit)\s+(?:saying|being|acting|treating)\b[^.!?\n]{0,60}"
    r"\b(?:read[- ]only|read only|no edits?|constraint|restriction)\b|"
    r"\b(?:lift|lifting|remove|removing|clear|clearing|drop|dropping)\b[^.!?\n]{0,40}"
    r"\b(?:read[- ]only|read only|no[- ]edit|constraint|restriction)\b",
    re.IGNORECASE,
)
_NEGATED_ALLOW = re.compile(
    r"\b(?:not|never|no|nor|haven['’]?t|havent|didn['’]?t|didnt|don't|dont|"
    r"do not|did not)\s+(?:approved?|authoriz(?:e|ed)|authoris(?:e|ed)|allowed|"
    r"permitted)\b|"
    r"\b(?:i|we)\s+(?:have\s+not|have\s+no|did\s+not|never|didn['’]?t|didnt)\s+"
    r"(?:told|said|approved?|authorized|authorised|allowed|permitted)\b",
    re.IGNORECASE,
)
_QUESTION = re.compile(r"\?\s*$")
_CHALLENGE = re.compile(
    r"\b(?:who|what|why|when|where|how)\s+(?:told|said|says?|gave|made)\b",
    re.IGNORECASE,
)
_EDIT_REQUEST = re.compile(
    r"^\s*(?:(?:ok|okay|yes|yeah|sure|please|now|then|and|also|but|no|nope|"
    r"nah|just)[\s,.:!-]+)*"
    r"(?:edit|modify|change|update|write|create|delete|remove|implement|fix|patch|"
    r"refactor|rewrite|apply|add)\b",
    re.IGNORECASE,
)
_SHORT_APPROVAL = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|ok|okay|sure|fine|alright|please)[\s,.!:;-]+)*"
    r"(?:go ahead|do it|proceed|approved?|authorized?|authorised?|"
    r"make (?:the )?changes?|fix it|implement it|apply it)[\s.!]*$",
    re.IGNORECASE,
)
_EDIT_EFFECT_TOOLS = frozenset({"file_system.write_file", "file_system.edit"})
_FILLER = frozenset({
    "ok",
    "okay",
    "thanks",
    "thank you",
    "got it",
    "great",
    "cool",
    "dzięki",
    "dzieki",
    "dziękuję",
    "dziekuje",
    "jasne",
    "dobrze",
})


def _eligible(entry: JsonObject) -> bool:
    source = entry.get("source")
    if not isinstance(source, str) or source not in {"turn_start", "turn_steer"}:
        return False
    if (
        entry.get("type") != "message"
        or entry.get("role") != "user"
        or entry.get("generationStatus") != "completed"
        or entry.get("injected") is True
    ):
        return False
    outcome = entry.get("outcome")
    if outcome is not None and (
        not isinstance(outcome, dict) or outcome.get("type") != "committed"
    ):
        return False
    display = entry.get("userDisplayContent")
    blocks = display.get("content") if isinstance(display, dict) else None
    return not isinstance(blocks, list) or not any(
        isinstance(block, dict)
        and isinstance((kind := block.get("type")), str)
        and kind in {"vibe.session_message", "vibe.scheduled_loop"}
        for block in blocks
    )


def direct_text(entry: JsonObject) -> str:
    """Return the projected user's words, never a parent agent's task."""
    content = entry.get("content")
    if not _eligible(entry) or "parentFocus" in entry or not isinstance(content, list):
        return ""
    text_parts: list[str] = []
    remaining = _MAX_DIRECT_TEXT_CHARS
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        text = block.get("text")
        if isinstance(text, str) and text:
            text_parts.append(text[:remaining])
            remaining -= len(text_parts[-1])
            if not remaining:
                break
    visible = _visible_text("\n".join(text_parts))
    return "" if not visible or _is_loop_command(visible) else visible


def is_continuation(text: str) -> bool:
    """Whether direct text asks to resume or keep the current work going."""
    visible = _visible_text(text)
    return bool(
        visible
        and not _NEGATED_CONTINUATION.search(visible)
        and _CONTINUATION.search(visible)
    )


def paused(entries: Sequence[JsonObject]) -> bool:
    """Whether the latest direct or inherited user direction requests a pause."""
    for entry in history_scan_backward(entries):
        if "parentFocus" in entry and _eligible(entry):
            inherited = _decode_note(entry["parentFocus"])
            return inherited is not None and inherited[0]
        text = direct_text(entry)
        if text and not _is_filler(text):
            return _is_pause(text)
    return False


def focus_note(entries: Sequence[JsonObject]) -> str:
    """Keep the latest constraint through continuations and compaction."""
    is_paused: bool | None = None
    scope: str | None = None
    for entry in history_scan_backward(entries):
        if "parentFocus" in entry and _eligible(entry):
            if inherited := _decode_note(entry["parentFocus"]):
                if is_paused is None:
                    is_paused = inherited[0]
                scope = inherited[1]
            break
        if _completed_edit_effect(entry):
            scope = "editing is explicitly allowed"
            break
        text = direct_text(entry)
        if not text or _is_filler(text):
            continue
        if is_paused is None:
            is_paused = _is_pause(text)
        if _denies_constraint(text):
            scope = None
            break
        if _allows_edit(text):
            scope = "editing is explicitly allowed"
            break
        if constraint := _scope_constraint(text):
            scope = constraint
            break
        if _supersedes_scope(text):
            scope = None
            break
    if not is_paused and scope is None:
        return ""
    parts = []
    if is_paused:
        parts.append("the latest direct user correction requests a pause")
    if scope is not None:
        parts.append(f"current user constraint: {scope}")
    return (_NOTE_PREFIX + "; ".join(parts))[:_MAX_FOCUS_NOTE_CHARS]


def _visible_text(text: str) -> str:
    lines: list[str] = []
    fence_char: str | None = None
    fence_length = 0
    for line in text[:_MAX_DIRECT_TEXT_CHARS].splitlines():
        fence = _FENCE.match(line)
        if fence is not None:
            marker = fence.group(1)
            marker_char = marker[0]
            if fence_char is None:
                fence_char = marker_char
                fence_length = len(marker)
            elif marker_char == fence_char and len(marker) >= fence_length:
                fence_char = None
                fence_length = 0
            continue
        if fence_char is not None or _QUOTE_LINE.match(line):
            continue
        line = _INLINE_CODE.sub(" ", line)
        lines.append(line)
    visible = _QUOTED_TEXT.sub(" ", " ".join(lines))
    visible = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", visible)
    return _WHITESPACE.sub(" ", visible).strip()


def _is_loop_command(text: str) -> bool:
    return text.split(None, 1)[0].casefold() == "/loop"


def _is_filler(text: str) -> bool:
    normalized = re.sub(r"[^\w\s]", "", text.casefold())
    return _WHITESPACE.sub(" ", normalized).strip() in _FILLER


def _denies_constraint(text: str) -> bool:
    folded = text.casefold()
    mentions_constraint = (
        _READ_ONLY.search(text) is not None
        or _NO_EDIT.search(text) is not None
        or "constraint" in folded
        or "restriction" in folded
    )
    if not mentions_constraint:
        return False
    return bool(_CONSTRAINT_DENIAL.search(text) or _QUESTION.search(text))


def _allows_edit(text: str) -> bool:
    if _READ_ONLY.search(text) or _NO_EDIT.search(text) or _denies_constraint(text):
        return False
    if any(p.search(text) for p in (_QUESTION, _CHALLENGE, _NEGATED_ALLOW)):
        return False
    return bool(_EDIT_ACTION.search(text))


def _supersedes_scope(text: str) -> bool:
    if _denies_constraint(text) or _allows_edit(text):
        return True
    if is_continuation(text) or _is_pause(text):
        return False
    return bool(
        _APPROVAL.search(text)
        or _EDIT_REQUEST.search(text)
        or _SHORT_APPROVAL.search(text)
    )


def _completed_edit_effect(entry: JsonObject) -> bool:
    if entry.get("type") != "effect" or entry.get("generationStatus") != "completed":
        return False
    detail = entry.get("detail")
    state = entry.get("state")
    return (
        isinstance(detail, dict)
        and detail.get("toolName") in _EDIT_EFFECT_TOOLS
        and isinstance(state, dict)
        and state.get("status") == "completed"
    )


def _is_pause(text: str) -> bool:
    if _allows_edit(text) or is_continuation(text) or _NEGATED_PAUSE.search(text):
        return False
    return bool(_PAUSE_START.search(text) or _PAUSE_PHRASE.search(text))


def _scope_constraint(text: str) -> str | None:
    if _denies_constraint(text):
        return None
    if _READ_ONLY.search(text):
        return "read-only, do not make edits"
    if _NO_EDIT.search(text):
        return "no edits"
    clauses = re.split(r"(?<=[.!?])\s+|\n+", text)
    for clause in reversed(clauses):
        cleaned = _WHITESPACE.sub(" ", clause).strip(" \t,;:-")
        if cleaned and _SCOPE_MARKER.search(cleaned):
            return cleaned[:_MAX_SCOPE_CHARS].replace(";", ",")
    return None


def _decode_note(note: object) -> tuple[bool, str | None] | None:
    if (
        not isinstance(note, str)
        or not note.startswith(_NOTE_PREFIX)
        or len(note) > _MAX_FOCUS_NOTE_CHARS
    ):
        return None
    is_paused = False
    scope: str | None = None
    for part in note[len(_NOTE_PREFIX) :].split("; "):
        if part == "the latest direct user correction requests a pause":
            is_paused = True
        elif part.startswith("current user constraint: "):
            scope = part.removeprefix("current user constraint: ")
    return is_paused, scope
