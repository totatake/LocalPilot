"""Session state machine transition rules and guards."""

from __future__ import annotations

from app.models import SessionState

ALLOWED_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.IDLE: frozenset({SessionState.PLANNING, SessionState.ERROR}),
    SessionState.PLANNING: frozenset(
        {
            SessionState.WAITING_PLAN_APPROVAL,
            SessionState.IDLE,
            SessionState.ERROR,
        }
    ),
    SessionState.WAITING_PLAN_APPROVAL: frozenset(
        {
            SessionState.PLANNING,
            SessionState.EXECUTING,
            SessionState.IDLE,
            SessionState.ERROR,
        }
    ),
    SessionState.EXECUTING: frozenset(
        {
            SessionState.WAITING_TOOL_APPROVAL,
            SessionState.COMPLETED,
            SessionState.IDLE,
            SessionState.ERROR,
        }
    ),
    SessionState.WAITING_TOOL_APPROVAL: frozenset(
        {
            SessionState.EXECUTING,
            SessionState.IDLE,
            SessionState.ERROR,
        }
    ),
    SessionState.COMPLETED: frozenset({SessionState.PLANNING, SessionState.ERROR}),
    SessionState.ERROR: frozenset({SessionState.PLANNING, SessionState.EXECUTING, SessionState.IDLE}),
}


class InvalidStateTransitionError(ValueError):
    """Raised when an invalid session state transition is attempted."""


def can_transition(current: SessionState, target: SessionState) -> bool:
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


def assert_transition(current: SessionState, target: SessionState) -> None:
    if not can_transition(current, target):
        raise InvalidStateTransitionError(
            f"Invalid transition from {current.value} to {target.value}."
        )
