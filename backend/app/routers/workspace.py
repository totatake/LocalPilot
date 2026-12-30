"""Workspace inspection, diff, checkpoints, rollback, command logs, and health endpoints."""

from __future__ import annotations

from pathlib import Path
import shutil
import uuid

from fastapi import APIRouter, HTTPException, Request

from app.config import Settings
from app.db import Database
from app.event_bus import EventBus
from app.git_checkpoint import (
    GitCheckpointError,
    create_checkpoint,
    get_workspace_diff,
    is_git_repo,
    rollback_to_checkpoint,
)
from app.models import (
    CheckpointRecord,
    CommandLogRecord,
    DiffResponse,
    HealthResponse,
    RollbackResponse,
    SessionDetail,
    SessionState,
)

router = APIRouter(prefix="/api", tags=["workspace"])


def _get_deps(request: Request) -> tuple[Settings, Database, EventBus]:
    return (
        request.app.state.settings,
        request.app.state.db,
        request.app.state.event_bus,
    )


def _resolve_session_root(settings: Settings, session: SessionDetail) -> Path:
    if session.project_path.strip():
        return Path(session.project_path).expanduser().resolve()
    return settings.target_project_path


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings, _, _ = _get_deps(request)
    target = settings.target_project_path
    exists = target.exists() and target.is_dir()
    git_ok = await is_git_repo(target) if exists else False
    return HealthResponse(
        ok=True,
        project_name=target.name or str(target),
        target_project_dir=str(target),
        target_exists=exists,
        is_git_repo=git_ok,
        rg_available=shutil.which("rg") is not None,
        llm_model=settings.llm_model,
        llm_base_url=settings.llm_base_url,
    )


@router.get("/sessions/{session_id}/diff", response_model=DiffResponse)
async def get_session_diff(request: Request, session_id: str) -> DiffResponse:
    settings, db, _ = _get_deps(request)
    session = await db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    diff_data = await get_workspace_diff(_resolve_session_root(settings, session))
    checkpoints = await db.list_checkpoints(session_id)
    return DiffResponse(**diff_data, checkpoints=checkpoints)


@router.get("/sessions/{session_id}/checkpoints", response_model=list[CheckpointRecord])
async def list_checkpoints(request: Request, session_id: str) -> list[CheckpointRecord]:
    _, db, _ = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return await db.list_checkpoints(session_id)


@router.post(
    "/sessions/{session_id}/checkpoints/{checkpoint_id}/rollback",
    response_model=RollbackResponse,
)
async def rollback_checkpoint(
    request: Request, session_id: str, checkpoint_id: str
) -> RollbackResponse:
    settings, db, event_bus = _get_deps(request)
    session = await db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    if session.state == SessionState.EXECUTING:
        raise HTTPException(
            status_code=409,
            detail="Cannot roll back while agent is actively executing. Cancel or wait first.",
        )

    checkpoint = await db.get_checkpoint(checkpoint_id)
    if checkpoint is None or checkpoint.session_id != session_id:
        raise HTTPException(status_code=404, detail="Checkpoint not found.")

    target_root = _resolve_session_root(settings, session)
    try:
        # Save a safety snapshot before rolling back so rollback itself is reversible
        safety_id = str(uuid.uuid4())
        safety_reason = f"Safety snapshot before rollback to {checkpoint_id[:8]}"
        safety_info = await create_checkpoint(target_root, safety_id, safety_reason)
        safety_cp = await db.create_checkpoint(
            session_id=session_id,
            approval_id=None,
            git_ref=safety_info["git_ref"],
            commit_sha=safety_info["commit_sha"],
            tree_sha=safety_info["tree_sha"],
            reason=safety_reason,
            checkpoint_id=safety_id,
        )
        result = await rollback_to_checkpoint(target_root, checkpoint.tree_sha)
    except GitCheckpointError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    await event_bus.publish(
        session_id,
        "checkpoint_rolled_back",
        {
            "rolled_back_to": checkpoint.model_dump(),
            "safety_checkpoint": safety_cp.model_dump(),
            "restored_files": result["restored_files"],
            "removed_files": result["removed_files"],
        },
    )

    diff_data = await get_workspace_diff(target_root)
    checkpoints = await db.list_checkpoints(session_id)
    return RollbackResponse(
        restored_files=result["restored_files"],
        removed_files=result["removed_files"],
        safety_checkpoint=safety_cp,
        rolled_back_to=checkpoint,
        diff=DiffResponse(**diff_data, checkpoints=checkpoints),
    )


@router.get("/sessions/{session_id}/commands", response_model=list[CommandLogRecord])
async def list_commands(request: Request, session_id: str) -> list[CommandLogRecord]:
    _, db, _ = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return await db.list_command_logs(session_id)
