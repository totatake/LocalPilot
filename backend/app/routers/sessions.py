"""Session, messaging, plan approval, tool approval, and SSE endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from app.agent.session_manager import ConflictError, NotFoundError, SessionManager
from app.config import Settings
from app.db import Database
from app.event_bus import EventBus
from app.models import (
    ApprovalDecisionRequest,
    ApprovalRecord,
    ApprovalStatus,
    CompressContextResponse,
    ContextStatsResponse,
    CreateSessionRequest,
    PlanResponse,
    ResumeSessionRequest,
    SendMessageRequest,
    SessionDetail,
    SessionSummary,
    UpdateSessionModelsRequest,
    UpdateSessionSettingsRequest,
)

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


def _get_deps(request: Request) -> tuple[Database, EventBus, SessionManager]:
    return (
        request.app.state.db,
        request.app.state.event_bus,
        request.app.state.session_manager,
    )


@router.post("", response_model=SessionSummary, status_code=status.HTTP_201_CREATED)
async def create_session(request: Request, body: CreateSessionRequest | None = None) -> SessionSummary:
    db, _, _ = _get_deps(request)
    settings: Settings = request.app.state.settings
    title = body.title if body else None
    requested_pid = (body.project_id or "").strip() if body else ""

    if requested_pid and requested_pid != "default":
        project = await db.get_project(requested_pid)
        if project is None:
            raise HTTPException(status_code=404, detail=f"Project not found: {requested_pid}")
    else:
        project = await db.get_default_project()
        if project is None and settings.has_target_project_dir:
            project = await db.ensure_default_project(settings.target_project_path)
        if project is None:
            all_projects = await db.list_projects()
            project = all_projects[0] if all_projects else None
        if project is None:
            raise HTTPException(
                status_code=400,
                detail="No project is registered yet. Create or register a project first.",
            )

    model_name = (body.model_name if body and body.model_name else settings.llm_model)
    plan_model_name = (
        body.plan_model_name
        if body and body.plan_model_name
        else (settings.llm_plan_model.strip() or None)
    )
    max_agent_steps = body.max_agent_steps if body and body.max_agent_steps else None
    return await db.create_session(
        title=title,
        project_id=project.id,
        project_path=project.path,
        model_name=model_name,
        plan_model_name=plan_model_name,
        max_agent_steps=max_agent_steps,
    )


@router.get("", response_model=list[SessionSummary])
async def list_sessions(
    request: Request,
    project_id: str | None = Query(default=None),
) -> list[SessionSummary]:
    db, _, session_manager = _get_deps(request)
    preview_manager = session_manager.preview_manager
    sessions = await db.list_sessions(project_id=project_id)
    enriched: list[SessionSummary] = []
    for s in sessions:
        pending = await db.get_pending_approval(s.id)
        enriched.append(
            s.model_copy(
                update={
                    "is_running": session_manager.is_running(s.id),
                    "has_pending_approval": pending is not None,
                    "active_preview_count": preview_manager.count_active_for_session(s.id),
                }
            )
        )
    return enriched


@router.get("/{session_id}", response_model=SessionDetail)
async def get_session(request: Request, session_id: str) -> SessionDetail:
    db, _, _ = _get_deps(request)
    detail = await db.get_session(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return detail


@router.patch("/{session_id}/models", response_model=SessionDetail)
async def update_session_models(
    request: Request, session_id: str, body: UpdateSessionModelsRequest
) -> SessionDetail:
    db, event_bus, _ = _get_deps(request)
    existing = await db.get_session(session_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Session not found.")

    clear_plan = body.plan_model_name is not None and not body.plan_model_name.strip()
    updated = await db.update_session_models(
        session_id,
        model_name=body.model_name if body.model_name and body.model_name.strip() else None,
        plan_model_name=body.plan_model_name if not clear_plan else None,
        clear_plan_model=clear_plan,
    )
    assert updated is not None
    await event_bus.publish(
        session_id,
        "session_updated",
        {
            "model_name": updated.model_name,
            "plan_model_name": updated.plan_model_name,
        },
    )
    return updated


@router.patch("/{session_id}/settings", response_model=SessionDetail)
async def update_session_settings(
    request: Request, session_id: str, body: UpdateSessionSettingsRequest
) -> SessionDetail:
    db, event_bus, _ = _get_deps(request)
    existing = await db.get_session(session_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Session not found.")

    clear_steps = body.max_agent_steps == 0
    updated = await db.update_session_settings(
        session_id,
        max_agent_steps=(None if clear_steps else body.max_agent_steps),
        clear_max_agent_steps=clear_steps,
    )
    assert updated is not None
    await event_bus.publish(
        session_id,
        "session_updated",
        {"max_agent_steps": updated.max_agent_steps},
    )
    return updated


@router.post("/{session_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume_session(
    request: Request,
    session_id: str,
    body: ResumeSessionRequest | None = None,
) -> dict:
    _, _, agent_manager = _get_deps(request)
    try:
        return await agent_manager.resume_session(
            session_id,
            mode=(body.mode if body else "auto"),
            max_steps=(body.max_steps if body else None),
            prompt=(body.prompt if body else None),
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{session_id}/context", response_model=ContextStatsResponse)
async def get_session_context(request: Request, session_id: str) -> ContextStatsResponse:
    _, _, session_manager = _get_deps(request)
    try:
        return await session_manager.compressor.get_stats(session_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{session_id}/compress", response_model=CompressContextResponse)
async def compress_session_context(
    request: Request, session_id: str
) -> CompressContextResponse:
    db, _, session_manager = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    if session_manager.is_running(session_id):
        raise HTTPException(
            status_code=409,
            detail="Cannot compress context while session is actively running.",
        )
    return await session_manager.compressor.compress(session_id, force=True)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(request: Request, session_id: str) -> None:
    db, _, agent_manager = _get_deps(request)
    detail = await db.get_session(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    if agent_manager.is_running(session_id):
        await agent_manager.cancel_session(session_id)
    await db.delete_session(session_id)


@router.post("/{session_id}/messages", status_code=status.HTTP_202_ACCEPTED)
async def send_message(
    request: Request, session_id: str, body: SendMessageRequest
) -> dict:
    _, _, agent_manager = _get_deps(request)
    try:
        msg = await agent_manager.submit_user_message(session_id, body.content)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"accepted": True, "message": msg.model_dump()}


@router.post("/{session_id}/cancel")
async def cancel_session(request: Request, session_id: str) -> dict:
    _, _, agent_manager = _get_deps(request)
    try:
        new_state = await agent_manager.cancel_session(session_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"cancelled": True, "state": new_state.value}


@router.get("/{session_id}/plan", response_model=PlanResponse)
async def get_plan(request: Request, session_id: str) -> PlanResponse:
    db, _, _ = _get_deps(request)
    session = await db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return PlanResponse(
        session_id=session.id,
        state=session.state,
        plan_markdown=session.plan_markdown,
        plan_version=session.plan_version,
        updated_at=session.updated_at,
    )


@router.post("/{session_id}/plan/approve", status_code=status.HTTP_202_ACCEPTED)
async def approve_plan(request: Request, session_id: str) -> dict:
    _, _, agent_manager = _get_deps(request)
    try:
        await agent_manager.approve_plan(session_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"accepted": True, "state": "EXECUTING"}


@router.get("/{session_id}/approvals", response_model=list[ApprovalRecord])
async def list_approvals(
    request: Request,
    session_id: str,
    approval_status: ApprovalStatus | None = Query(default=None, alias="status"),
) -> list[ApprovalRecord]:
    db, _, _ = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return await db.list_approvals(session_id, status=approval_status)


@router.post(
    "/{session_id}/approvals/{approval_id}/decision",
    response_model=ApprovalRecord,
)
async def decide_approval(
    request: Request,
    session_id: str,
    approval_id: str,
    body: ApprovalDecisionRequest,
) -> ApprovalRecord:
    _, _, agent_manager = _get_deps(request)
    try:
        return await agent_manager.decide_approval(
            session_id,
            approval_id,
            decision=body.decision,
            reason=body.reason,
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{session_id}/events")
async def stream_events(
    request: Request,
    session_id: str,
    last_event_id_query: int = Query(default=0, ge=0, alias="last_event_id"),
) -> StreamingResponse:
    db, event_bus, _ = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")

    header_val = request.headers.get("Last-Event-ID")
    last_event_id = last_event_id_query
    if header_val is not None and header_val.strip().isdigit():
        last_event_id = max(last_event_id, int(header_val.strip()))

    async def event_generator():
        async for frame in event_bus.subscribe(session_id, last_event_id=last_event_id):
            if await request.is_disconnected():
                break
            yield frame

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
