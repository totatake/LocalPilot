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


class CreateProjectRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=1024)
    name: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=500)


class InitProjectRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    display_name: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=500)
    init_git: bool = Field(default=True)


class CloneProjectRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=1024)
    name: str | None = Field(default=None, max_length=100)
    display_name: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=500)


class DeleteDirectoryRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    confirm_name: str = Field(..., min_length=1, max_length=100)


class DeleteDirectoryResponse(BaseModel):
    deleted: bool
    name: str
    path: str
    unregistered_project_id: str | None = None


class CreateSessionRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    project_id: str | None = Field(default=None, max_length=120)
    project_path: str | None = Field(default=None, max_length=1024)
    model_name: str | None = Field(default=None, max_length=200)
    plan_model_name: str | None = Field(default=None, max_length=200)
    max_agent_steps: int | None = Field(default=None, ge=1, le=500)


class SendMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=20000)


class ResumeSessionRequest(BaseModel):
    mode: Literal["auto", "execute", "plan"] = Field(default="auto")
    max_steps: int | None = Field(default=None, ge=1, le=500)
    prompt: str | None = Field(default=None, max_length=4000)


class ApprovalDecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=2000)


class UpdateSessionModelsRequest(BaseModel):
    model_name: str | None = Field(default=None, max_length=200)
    plan_model_name: str | None = Field(default=None, max_length=200)


class UpdateSessionSettingsRequest(BaseModel):
    max_agent_steps: int | None = Field(default=None, ge=0, le=500)


class ModelInfo(BaseModel):
    id: str
    owned_by: str = ""
    source: str = "strata"


class ModelsListResponse(BaseModel):
    models: list[ModelInfo] = Field(default_factory=list)
    default_model: str
    default_plan_model: str | None = None
    strata_reachable: bool = False
    error: str | None = None


class ContextStatsResponse(BaseModel):
    session_id: str
    total_messages: int
    uncompressed_messages: int
    compressed_messages: int
    estimated_chars: int
    threshold_chars: int
    has_summary: bool
    context_summary: str = ""
    compress_enabled: bool = True


class CompressContextResponse(BaseModel):
    compressed: bool
    compressed_count: int
    kept_count: int
    before_chars: int
    after_chars: int
    summary: str = ""


class PushKeys(BaseModel):
    p256dh: str = Field(..., min_length=1)
    auth: str = Field(..., min_length=1)


class PushSubscribeRequest(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=2048)
    keys: PushKeys
    user_agent: str = Field(default="", max_length=500)


class PushUnsubscribeRequest(BaseModel):
    endpoint: str = Field(..., min_length=1, max_length=2048)


class PushConfigResponse(BaseModel):
    enabled: bool
    vapid_public_key: str = ""
    subscription_count: int = 0


class PushSubscriptionRecord(BaseModel):
    id: str
    endpoint: str
    p256dh: str
    auth: str
    user_agent: str = ""
    created_at: str
    updated_at: str


# --- Stored / Response DTOs ---


class ProjectRecord(BaseModel):
    id: str
    name: str
    path: str
    folder_name: str = ""
    description: str = ""
    is_default: bool = False
    exists: bool = False
    is_git_repo: bool = False
    can_delete_directory: bool = False
    active_session_count: int = 0
    total_session_count: int = 0
    created_at: str
    updated_at: str


class ProjectCandidate(BaseModel):
    name: str
    path: str
    is_git_repo: bool = False
    already_registered: bool = False
    can_delete_directory: bool = False


class DiscoverProjectsResponse(BaseModel):
    base_dir: str
    exists: bool
    allowed_roots: list[str] = Field(default_factory=list)
    candidates: list[ProjectCandidate] = Field(default_factory=list)


class PreviewUrlItem(BaseModel):
    command_log_id: str
    port: int
    url: str = ""
    local_url: str
    scheme: str = "http"
    path: str = "/"
    is_background: bool = False
    active: bool = False


class SessionSummary(BaseModel):
    id: str
    title: str
    project_id: str = "default"
    project_path: str = ""
    model_name: str = ""
    plan_model_name: str | None = None
    max_agent_steps: int | None = None
    state: SessionState
    plan_version: int
    error_message: str | None = None
    is_running: bool = False
    has_pending_approval: bool = False
    active_preview_count: int = 0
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
    is_background: bool = False
    preview_urls: list[dict[str, Any]] = Field(default_factory=list)
    started_at: str
    finished_at: str | None = None


class SessionDetail(BaseModel):
    id: str
    title: str
    project_id: str = "default"
    project_path: str = ""
    model_name: str = ""
    plan_model_name: str | None = None
    max_agent_steps: int | None = None
    last_active_mode: Literal["plan", "execute"] | None = None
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
    target_project_dir: str = ""
    target_exists: bool
    is_git_repo: bool
    rg_available: bool
    llm_model: str
    llm_base_url: str
    tailscale_host: str = ""
    preview_scheme: str = "http"
    project_base_dir: str = ""
    project_count: int = 0
    stt_available: bool = False
    push_enabled: bool = False
    https_enabled: bool = False
    https_port: int | None = None
    default_max_agent_steps: int = 80
