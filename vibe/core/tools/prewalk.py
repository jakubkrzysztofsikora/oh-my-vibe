"""Prewalk — plan on a strong model, hand off to a fast model at first edit.

omp's Prewalk feature: start a task on a strong planning model, then
automatically hand off to a fast model when the first file edit happens.
Todo-gated, once per task, same session.

Usage:
    /prewalk           — enable prewalk for this session
    /prewalk @task     — enable for a specific task
    /prewalk restart   — re-arm prewalk after it has fired
    /prewalk off       — disable

The handoff fires when:
    1. Prewalk is armed for the session
    2. A todo item transitions to in_progress (first edit about to happen)
    3. The current model is the 'plan' role (strong model)
    4. The 'smol' role has a different model configured (fast model)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class PrewalkState(Enum):
    """Prewalk arming state."""

    DISARMED = "disarmed"
    ARMED = "armed"
    FIRED = "fired"


@dataclass
class PrewalkConfig:
    """Configuration for prewalk handoff."""

    enabled: bool = False
    plan_role: str = "plan"  # Role to hand off FROM
    fast_role: str = "smol"  # Role to hand off TO
    fire_on_first_edit: bool = True
    once_per_task: bool = True


@dataclass
class PrewalkSession:
    """Per-session prewalk state."""

    state: PrewalkState = PrewalkState.DISARMED
    config: PrewalkConfig = field(default_factory=PrewalkConfig)
    handoff_count: int = 0
    last_handoff_task: str | None = None

    def arm(self, task: str | None = None) -> None:
        """Arm prewalk for the session or a specific task."""
        self.state = PrewalkState.ARMED
        self.config.enabled = True
        self.last_handoff_task = task

    def disarm(self) -> None:
        """Disable prewalk."""
        self.state = PrewalkState.DISARMED
        self.config.enabled = False

    def restart(self) -> None:
        """Re-arm after firing."""
        self.state = PrewalkState.ARMED
        self.handoff_count = 0

    def should_fire(self, current_role: str, is_first_edit: bool) -> bool:
        """Check if the handoff should fire now."""
        if self.state != PrewalkState.ARMED:
            return False
        if not self.config.enabled:
            return False
        if not self.config.fire_on_first_edit or not is_first_edit:
            return False
        if current_role != self.config.plan_role:
            return False
        if self.config.once_per_task and self.state == PrewalkState.FIRED:
            return False
        return True

    def fire(self) -> tuple[str, str]:
        """Fire the handoff. Returns (from_role, to_role)."""
        self.state = PrewalkState.FIRED
        self.handoff_count += 1
        return (self.config.plan_role, self.config.fast_role)


def format_prewalk_status(session: PrewalkSession) -> str:
    """Format the current prewalk status for display."""
    if session.state == PrewalkState.DISARMED:
        return "Prewalk: off"
    if session.state == PrewalkState.ARMED:
        return (
            f"Prewalk: armed ({session.config.plan_role} → "
            f"{session.config.fast_role} at first edit)"
        )
    return (
        f"Prewalk: fired {session.handoff_count}x "
        f"({session.config.plan_role} → {session.config.fast_role})"
    )
