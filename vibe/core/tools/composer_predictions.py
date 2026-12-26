"""Composer predictions — AI-powered suggestions for what the user types next.

Three related features (omp parity):

1. **Next prompt suggestion**: After an agent turn settles and the input is
   empty, compute the most logical next instruction. Displayed as ghost text
   in the input box. Accept with a keybinding.

2. **Autosuggest reply**: When the latest agent message requires user input
   (decision, confirmation, clarification), show up to 3 likely replies.
   Cycle with arrow keys.

3. **Prompt autocomplete**: Ghost suggestions as the user types, based on
   conversation context. Accept word-by-word or in full.

All predictions are opt-in (config flag) and can be disabled per-session.
Predictions send conversation context to a model, so they add to usage.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol


class PredictionTrigger(Enum):
    """What triggered the prediction request."""

    TURN_SETTLED = "turn_settled"  # Agent finished, input is empty
    QUESTION_ASKED = "question_asked"  # Agent asked for user input
    TYPING = "typing"  # User is typing in the composer


class PredictionDisplay(Enum):
    """How predictions are displayed."""

    GHOST = "ghost"  # Inline grey text in the input box
    WIDGET = "widget"  # Widget below the input box
    BOTH = "both"


@dataclass
class Prediction:
    """One predicted next input."""

    text: str
    trigger: PredictionTrigger
    confidence: float = 1.0
    requires_input: bool = False  # True when agent asked a question


@dataclass
class ComposerPredictionConfig:
    """Configuration for composer predictions."""

    enabled: bool = False
    display: PredictionDisplay = PredictionDisplay.GHOST
    max_suggestions: int = 3
    trigger_on_turn_settled: bool = True
    trigger_on_question: bool = True
    trigger_on_typing: bool = False  # Off by default — costs tokens per keystroke
    model_role: str = "smol"  # Use fast/cheap model for predictions
    accept_key: str = "alt+/"  # Keybinding to accept ghost text
    cycle_key: str = "alt+<>"  # Keybinding to cycle suggestions


@dataclass
class ComposerPredictionState:
    """Per-session prediction state."""

    config: ComposerPredictionConfig = field(default_factory=ComposerPredictionConfig)
    current_suggestions: list[Prediction] = field(default_factory=list)
    selected_index: int = 0
    ghost_text: str = ""
    last_trigger: PredictionTrigger | None = None

    def clear(self) -> None:
        """Clear current suggestions (e.g., when user starts typing)."""
        self.current_suggestions = []
        self.selected_index = 0
        self.ghost_text = ""

    def cycle(self, direction: int) -> Prediction | None:
        """Cycle through suggestions. Returns the newly selected one."""
        if not self.current_suggestions:
            return None
        self.selected_index = (
            self.selected_index + direction
        ) % len(self.current_suggestions)
        return self.current_suggestions[self.selected_index]

    def accept(self) -> str | None:
        """Accept the current suggestion. Returns the text to insert."""
        if not self.current_suggestions:
            return self.ghost_text or None
        return self.current_suggestions[self.selected_index].text


class PredictionProvider(Protocol):
    """Pluggable prediction backend.

    Implementations call a model with conversation context and return
    ranked suggestions. The default implementation is a no-op stub;
    a real implementation would call the app server's model endpoint.
    """

    def predict_next_prompt(
        self,
        conversation_context: str,
        max_suggestions: int,
    ) -> list[Prediction]: ...

    def predict_replies(
        self,
        agent_message: str,
        conversation_context: str,
        max_suggestions: int,
    ) -> list[Prediction]: ...

    def predict_completion(
        self,
        current_draft: str,
        conversation_context: str,
    ) -> str: ...


class NoOpPredictionProvider:
    """Default no-op provider. Returns empty suggestions."""

    def predict_next_prompt(
        self,
        conversation_context: str,
        max_suggestions: int,
    ) -> list[Prediction]:
        return []

    def predict_replies(
        self,
        agent_message: str,
        conversation_context: str,
        max_suggestions: int,
    ) -> list[Prediction]:
        return []

    def predict_completion(
        self,
        current_draft: str,
        conversation_context: str,
    ) -> str:
        return ""


def should_trigger_prediction(
    state: ComposerPredictionState,
    trigger: PredictionTrigger,
    input_empty: bool,
) -> bool:
    """Check if a prediction should be triggered."""
    if not state.config.enabled:
        return False
    match trigger:
        case PredictionTrigger.TURN_SETTLED:
            return state.config.trigger_on_turn_settled and input_empty
        case PredictionTrigger.QUESTION_ASKED:
            return state.config.trigger_on_question
        case PredictionTrigger.TYPING:
            return state.config.trigger_on_typing
    return False


def format_ghost_text(prediction: Prediction, current_draft: str) -> str:
    """Format a prediction as ghost text appended to the current draft."""
    if prediction.text.startswith(current_draft):
        return prediction.text[len(current_draft):]
    return prediction.text
