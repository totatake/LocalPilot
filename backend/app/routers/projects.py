"""Multi-project registration, validation, listing, and deletion endpoints."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status

from app.agent.session_manager import SessionManager
from app.config import Settings
from app.db import Database
from app.git_checkpoint import is_git_repo
from app.models import CreateProjectRequest, ProjectRecord

router = APIRouter(prefix="/api/projects", tags=["projects"])

_FORBIDDEN_SYSTEM_PATHS = frozenset(
    {
        Path("/"),
        Path("/etc"),
        Path("/proc"),
        Path("/sys"),
        Path("/dev"),
        Path("/usr"),
        Path("/bin"),
        Path("/sbin"),
        Path("/boot"),
        Path("/var"),
        Path("/root"),
    }
)


def _get_deps(request: Request) -> tuple[Settings, Database, SessionManager]:
    return (
        request.app.state.settings,
        request.app.state.db,
        request.app.state.session_manager,
    )


async def _enrich_project(
    project: ProjectRecord,
    session_counts: dict[str, int],
    active_counts: dict[str, int],
) -> ProjectRecord:
    p = Path(project.path)
    exists = p.exists() and p.is_dir()
    git_ok = await is_git_repo(p) if exists else False
    return project.model_copy(
        update={
            "exists": exists,
            "is_git_repo": git_ok,
            "total_session_count": session_counts.get(project.id, 0),
            "active_session_count": active_counts.get(project.id, 0),
        }
    )


def _validate_project_path(raw_path: str, settings: Settings) -> Path:
    text = raw_path.strip()
    if not text or "\x00" in text:
        raise HTTPException(status_code=400, detail="Project path must be non-empty.")

    resolved = Path(text).expanduser().resolve()

    if resolved in _FORBIDDEN_SYSTEM_PATHS:
        raise HTTPException(
            status_code=400, detail=f"System directory cannot be registered: {resolved}"
        )

    allowed_roots = settings.allowed_project_root_paths
    if allowed_roots:
        if not any(resolved.is_relative_to(root) for root in allowed_roots):
            roots_str = ", ".join(str(r) for r in allowed_roots)
            raise HTTPException(
                status_code=403,
                detail=f"Project path must be inside ALLOWED_PROJECT_ROOTS ({roots_str}).",
            )

    if not resolved.exists() or not resolved.is_dir():
        raise HTTPException(
            status_code=400, detail=f"Directory does not exist: {resolved}"
        )

    return resolved


@router.get("", response_model=list[ProjectRecord])
async def list_projects(request: Request) -> list[ProjectRecord]:
    _, db, session_manager = _get_deps(request)
    projects = await db.list_projects()
    sessions = await db.list_sessions()
    total_counts: dict[str, int] = {}
    active_counts: dict[str, int] = {}
    for s in sessions:
        total_counts[s.project_id] = total_counts.get(s.project_id, 0) + 1
        if session_manager.is_running(s.id):
            active_counts[s.project_id] = active_counts.get(s.project_id, 0) + 1

    return [await _enrich_project(p, total_counts, active_counts) for p in projects]


@router.post("", response_model=ProjectRecord, status_code=status.HTTP_201_CREATED)
async def create_project(request: Request, body: CreateProjectRequest) -> ProjectRecord:
    settings, db, _ = _get_deps(request)
    resolved = _validate_project_path(body.path, settings)

    existing = await db.get_project_by_path(str(resolved))
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Project already registered: {resolved}",
        )

    name = (body.name or "").strip() or resolved.name or str(resolved)
    created = await db.create_project(
        name=name,
        path=str(resolved),
        description=body.description,
    )
    return await _enrich_project(created, {}, {})


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(request: Request, project_id: str) -> None:
    _, db, session_manager = _get_deps(request)
    project = await db.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if project.is_default:
        raise HTTPException(
            status_code=400, detail="Default project cannot be deleted."
        )

    project_sessions = await db.list_sessions(project_id=project_id)
    if any(session_manager.is_running(s.id) for s in project_sessions):
        raise HTTPException(
            status_code=409,
            detail="Cannot delete project while one of its sessions is running.",
        )

    await db.delete_project(project_id)
