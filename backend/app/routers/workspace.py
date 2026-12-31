"""Workspace inspection, overview SSE, diff, checkpoint preview/rollback, previews, command stop, and health endpoints."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from app.agent.session_manager import SessionManager
from app.config import Settings
from app.db import Database
from app.event_bus import EventBus
from app.git_checkpoint import (
    GitCheckpointError,
    create_checkpoint,
    get_checkpoint_rollback_diff,
    get_workspace_diff,
    is_git_repo,
    rollback_to_checkpoint,
)
from app.models import (
    CheckpointRecord,
    CommandLogRecord,
    DiffResponse,
    HealthResponse,
    ModelsListResponse,
    PreviewUrlItem,
    RollbackResponse,
    SessionDetail,
    SessionState,
)
from app.preview_detector import PreviewProcessManager

router = APIRouter(prefix="/api", tags=["workspace"])


def _get_deps(
    request: Request,
) -> tuple[Settings, Database, EventBus, SessionManager, PreviewProcessManager]:
    return (
        request.app.state.settings,
        request.app.state.db,
        request.app.state.event_bus,
        request.app.state.session_manager,
        request.app.state.preview_manager,
    )


def _resolve_session_root(settings: Settings, session: SessionDetail) -> Path:
    if session.project_path.strip():
        return Path(session.project_path).expanduser().resolve()
    return settings.target_project_path


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings, db, _, _, _ = _get_deps(request)
    projects = await db.list_projects()
    if settings.has_target_project_dir:
        target = settings.target_project_path
        exists = target.exists() and target.is_dir()
        git_ok = await is_git_repo(target) if exists else False
        project_name = target.name or str(target)
        target_str = str(target)
    elif projects:
        first = Path(projects[0].path)
        exists = first.exists() and first.is_dir()
        git_ok = await is_git_repo(first) if exists else False
        project_name = projects[0].name or first.name or str(first)
        target_str = str(first)
    else:
        base = settings.project_base_path
        exists = base.exists() and base.is_dir()
        git_ok = False
        project_name = ""
        target_str = ""
    push_service = getattr(request.app.state, "push_service", None)
    return HealthResponse(
        ok=True,
        project_name=project_name,
        target_project_dir=target_str,
        target_exists=exists,
        is_git_repo=git_ok,
        rg_available=shutil.which("rg") is not None,
        llm_model=settings.llm_model,
        llm_base_url=settings.llm_base_url,
        tailscale_host=settings.tailscale_host,
        preview_scheme=settings.preview_scheme,
        project_base_dir=str(settings.project_base_path),
        project_count=len(projects),
        stt_available=bool(settings.stt_base_url.strip()),
        push_enabled=bool(push_service and push_service.enabled),
        https_enabled=settings.is_https_configured,
        https_port=settings.https_port if settings.is_https_configured else None,
        default_max_agent_steps=settings.max_agent_steps,
    )


@router.get("/tls/ca.crt")
async def download_ca_cert(request: Request) -> FileResponse:
    """Serve the public LocalPilot root CA certificate (never serves private keys)."""
    settings, _, _, _, _ = _get_deps(request)
    ca_path = settings.tls_ca_cert_path
    if not ca_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Local CA certificate not found. Run './localpilot tls init <LAN_IP>' first.",
        )
    try:
        pem_text = ca_path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail=f"Unable to read CA certificate: {exc}") from exc

    if "-----BEGIN CERTIFICATE-----" not in pem_text or "PRIVATE KEY" in pem_text:
        raise HTTPException(
            status_code=400,
            detail="Configured TLS CA path does not contain a public X.509 certificate.",
        )

    return FileResponse(
        str(ca_path),
        media_type="application/x-x509-ca-cert",
        filename="localpilot-ca.crt",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/models", response_model=ModelsListResponse)
async def list_models(request: Request) -> ModelsListResponse:
    settings, _, _, session_manager, _ = _get_deps(request)
    llm_client = session_manager.llm_client
    lister = getattr(llm_client, "list_models", None)
    if callable(lister):
        data = await lister()
        return ModelsListResponse(**data)
    fallback_ids = []
    for mid in [settings.llm_model, settings.llm_plan_model, *settings.available_models_list]:
        cleaned = (mid or "").strip()
        if cleaned and cleaned not in fallback_ids:
            fallback_ids.append(cleaned)
    return ModelsListResponse(
        models=[{"id": mid, "owned_by": "", "source": "config"} for mid in fallback_ids],
        default_model=settings.llm_model,
        default_plan_model=settings.llm_plan_model.strip() or None,
        strata_reachable=False,
        error="LLM client does not implement model listing.",
    )


@router.post("/audio/transcribe")
async def transcribe_audio(
    request: Request,
    file: UploadFile = File(...),
    language: str = Form(default="ja"),
) -> dict:
    """Optional server-side Whisper / OpenAI-compatible STT proxy when STT_BASE_URL is set."""
    settings, _, _, _, _ = _get_deps(request)
    stt_base = settings.stt_base_url.strip().rstrip("/")
    if not stt_base:
        raise HTTPException(
            status_code=503,
            detail="STT_BASE_URL is not configured. Use browser Web Speech API instead.",
        )

    endpoint = (
        stt_base
        if stt_base.endswith("/audio/transcriptions")
        else f"{stt_base}/audio/transcriptions"
    )
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded audio file is empty.")

    files = {
        "file": (
            file.filename or "recording.webm",
            content,
            file.content_type or "audio/webm",
        )
    }
    data = {
        "model": settings.stt_model,
        "language": language.split("-")[0] if language else "ja",
    }
    headers = {"Authorization": f"Bearer {settings.stt_api_key}"}

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(endpoint, headers=headers, files=files, data=data)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        detail = str(exc).strip() or type(exc).__name__
        raise HTTPException(status_code=502, detail=f"STT transcription failed: {detail}") from exc

    return {"text": str(payload.get("text", "")).strip()}


@router.get("/events")
async def stream_overview_events(request: Request) -> StreamingResponse:
    """Global unified SSE stream for parallel session state, approval, and preview updates."""
    _, _, event_bus, _, _ = _get_deps(request)

    async def event_generator():
        async for frame in event_bus.subscribe_overview():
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


@router.get("/sessions/{session_id}/diff", response_model=DiffResponse)
async def get_session_diff(request: Request, session_id: str) -> DiffResponse:
    settings, db, _, _, _ = _get_deps(request)
    session = await db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    diff_data = await get_workspace_diff(_resolve_session_root(settings, session))
    checkpoints = await db.list_checkpoints(session_id)
    return DiffResponse(**diff_data, checkpoints=checkpoints)


@router.get("/sessions/{session_id}/checkpoints", response_model=list[CheckpointRecord])
async def list_checkpoints(request: Request, session_id: str) -> list[CheckpointRecord]:
    _, db, _, _, _ = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    return await db.list_checkpoints(session_id)


@router.get(
    "/sessions/{session_id}/checkpoints/{checkpoint_id}/diff",
    response_model=DiffResponse,
)
async def get_checkpoint_diff(
    request: Request, session_id: str, checkpoint_id: str
) -> DiffResponse:
    settings, db, _, _, _ = _get_deps(request)
    session = await db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    checkpoint = await db.get_checkpoint(checkpoint_id)
    if checkpoint is None or checkpoint.session_id != session_id:
        raise HTTPException(status_code=404, detail="Checkpoint not found.")

    diff_data = await get_checkpoint_rollback_diff(
        _resolve_session_root(settings, session), checkpoint.tree_sha
    )
    checkpoints = await db.list_checkpoints(session_id)
    return DiffResponse(**diff_data, checkpoints=checkpoints)


@router.post(
    "/sessions/{session_id}/checkpoints/{checkpoint_id}/rollback",
    response_model=RollbackResponse,
)
async def rollback_checkpoint(
    request: Request, session_id: str, checkpoint_id: str
) -> RollbackResponse:
    settings, db, event_bus, session_manager, _ = _get_deps(request)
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
    async with session_manager.get_project_lock(target_root):
        try:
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
    _, db, _, _, preview_manager = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    logs = await db.list_command_logs(session_id)
    updated_logs: list[CommandLogRecord] = []
    for log in logs:
        active = preview_manager.is_active(log.id)
        previews = [
            {**p, "active": active if p.get("is_background") else False}
            for p in log.preview_urls
        ]
        updated_logs.append(log.model_copy(update={"preview_urls": previews}))
    return updated_logs


@router.post("/sessions/{session_id}/commands/{command_log_id}/stop")
async def stop_background_command(
    request: Request, session_id: str, command_log_id: str
) -> dict:
    _, db, _, _, preview_manager = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    log = await db.get_command_log(command_log_id)
    if log is None or log.session_id != session_id:
        raise HTTPException(status_code=404, detail="Command log not found.")
    stopped = await preview_manager.stop(command_log_id)
    return {"stopped": stopped, "command_log_id": command_log_id}


@router.get("/sessions/{session_id}/previews", response_model=list[PreviewUrlItem])
async def list_session_previews(request: Request, session_id: str) -> list[PreviewUrlItem]:
    _, db, _, _, preview_manager = _get_deps(request)
    if await db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found.")
    logs = await db.list_command_logs(session_id)
    items: list[PreviewUrlItem] = []
    for log in logs:
        active = preview_manager.is_active(log.id)
        for p in log.preview_urls:
            items.append(
                PreviewUrlItem(
                    command_log_id=str(p.get("command_log_id", log.id)),
                    port=int(p["port"]),
                    url=str(p.get("url", "")),
                    local_url=str(p.get("local_url", f"http://localhost:{p['port']}/")),
                    scheme=str(p.get("scheme", "http")),
                    path=str(p.get("path", "/")),
                    is_background=bool(p.get("is_background", log.is_background)),
                    active=active if log.is_background else False,
                )
            )
    return items
