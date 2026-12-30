"""Enums and Pydantic DTOs for LocalPilot API and storage."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class SessionState(str, Enum):
    IDLE = "IDLE"
    PLANNING = "PLANNING"
    WAITING_PLAN_APPROVAL = "WAITING_PLAN_APPROVAL"
    EXECUTING = "EXECUTING"
    WAITING_TOOL_APPROVAL = "WAITING_TOOL_APPROVAL"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class CommandStatus(str, Enum):
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"


# --- Request DTOs ---


class CreateSessionRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    project_id: str | None = Field(default=None, max_length=120)
    project_path: str | None = Field(default=None, max_length=1024)
    model_name: str | None = Field(default=None, max_length=200)
    plan_model_name: str | None = Field(default=None, max_length=200)


class SendMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=20000)


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=2000)


# --- Stored / Response DTOs ---


class SessionSummary(BaseModel):
    id: str
    title: str
    project_id: str = "default"
    project_path: str = ""
    model_name: str = ""
    plan_model_name: str | None = None
    state: SessionState
    plan_version: int
    error_message: str | None = None
    created_at: str
    updated_at: str


class MessageRecord(BaseModel):
    id: int
    session_id: str
    role: str
    content: str
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    is_compressed: bool = False
    created_at: str


class StoredEvent(BaseModel):
    id: int
    session_id: str
    type: str
    payload: dict[str, Any]
    created_at: str


class ApprovalRecord(BaseModel):
    id: str
    session_id: str
    tool_call_id: str
    tool_name: str
    arguments: dict[str, Any]
    preview: dict[str, Any]
    status: ApprovalStatus
    rejection_reason: str | None = None
    checkpoint_id: str | None = None
    created_at: str
    resolved_at: str | None = None


class CheckpointRecord(BaseModel):
    id: str
    session_id: str
    approval_id: str | None = None
    git_ref: str
    commit_sha: str
    tree_sha: str
    reason: str
    created_at: str


class CommandLogRecord(BaseModel):
    id: str
    session_id: str
    approval_id: str | None = None
    command: str
    workdir: str
    status: CommandStatus
    exit_code: int | None = None
    output: str = ""
    llm_output_tail: str = ""
    started_at: str
    finished_at: str | None = None


class SessionDetail(BaseModel):
    id: str
    title: str
    project_id: str = "default"
    project_path: str = ""
    model_name: str = ""
    plan_model_name: str | None = None
    context_summary: str = ""
    state: SessionState
    plan_markdown: str
    plan_version: int
    error_message: str | None = None
    created_at: str
    updated_at: str
    messages: list[MessageRecord] = Field(default_factory=list)
    pending_approval: ApprovalRecord | None = None
    latest_event_id: int = 0


class PlanResponse(BaseModel):
    session_id: str
    state: SessionState
    plan_markdown: str
    plan_version: int
    updated_at: str


class FileDiffItem(BaseModel):
    path: str
    status: str  # modified | added | deleted | renamed | binary
    additions: int
    deletions: int
    diff: str


class DiffResponse(BaseModel):
    is_git_repo: bool
    has_head: bool
    total_files: int
    total_additions: int
    total_deletions: int
    files: list[FileDiffItem] = Field(default_factory=list)
    raw_diff: str = ""
    checkpoints: list[CheckpointRecord] = Field(default_factory=list)
    error: str | None = None


class RollbackResponse(BaseModel):
    restored_files: int
    removed_files: int
    safety_checkpoint: CheckpointRecord | None = None
    rolled_back_to: CheckpointRecord
    diff: DiffResponse


class HealthResponse(BaseModel):
    ok: bool
    project_name: str
    target_project_dir: str
    target_exists: bool
    is_git_repo: bool
    rg_available: bool
    llm_model: str
    llm_base_url: str
