"""Compatibility re-exports for SessionManager."""

from __future__ import annotations

from app.agent.session_manager import (
    ConflictError,
    NotFoundError,
    SessionManager,
    SessionRuntime,
)

AgentManager = SessionManager

__all__ = [
    "AgentManager",
    "ConflictError",
    "NotFoundError",
    "SessionManager",
    "SessionRuntime",
]
