"""Multi-project registration, discovery, creation, cloning, listing, and deletion endpoints."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, status

from app.agent.session_manager import SessionManager
from app.config import Settings
from app.db import Database
from app.git_checkpoint import is_git_repo
from app.models import (
    CloneProjectRequest,
    CreateProjectRequest,
    DiscoverProjectsResponse,
    InitProjectRequest,
    ProjectCandidate,
    ProjectRecord,
)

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

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SCP_GIT_URL_RE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._/~-]+$")
_STARTER_GITIGNORE = ".env\n.venv/\n__pycache__/\nnode_modules/\ndist/\n.DS_Store\n"
_DISCOVER_LIMIT = 100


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
    *,
    protect_default: bool = True,
) -> ProjectRecord:
    p = Path(project.path)
    exists = p.exists() and p.is_dir()
    git_ok = await is_git_repo(p) if exists else False
    return project.model_copy(
        update={
            "is_default": bool(project.is_default and protect_default),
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


def _validate_base_dir(settings: Settings) -> Path:
    base = settings.project_base_path.expanduser().resolve()
    if base in _FORBIDDEN_SYSTEM_PATHS:
        raise HTTPException(
            status_code=400, detail=f"Base directory cannot be a system directory: {base}"
        )
    allowed_roots = settings.allowed_project_root_paths
    if allowed_roots and not any(base.is_relative_to(root) for root in allowed_roots):
        roots_str = ", ".join(str(r) for r in allowed_roots)
        raise HTTPException(
            status_code=403,
            detail=f"PROJECT_BASE_DIR must be inside ALLOWED_PROJECT_ROOTS ({roots_str}).",
        )
    return base


def _validate_project_slug(raw_name: str) -> str:
    name = raw_name.strip()
    if not name or ".." in name or name == ".git" or not _SLUG_RE.match(name):
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid project folder name. Use 1-100 ASCII characters "
                "(letters, digits, '.', '_', '-') starting with a letter or digit."
            ),
        )
    return name


def _validate_git_url(raw_url: str) -> str:
    url = raw_url.strip()
    if not url or "\x00" in url or any(ch.isspace() for ch in url) or url.startswith("-"):
        raise HTTPException(status_code=400, detail="Invalid Git repository URL.")

    if _SCP_GIT_URL_RE.match(url):
        return url

    parsed = urlparse(url)
    if parsed.scheme in ("https", "http", "ssh") and parsed.netloc and parsed.path.strip("/"):
        return url

    raise HTTPException(
        status_code=400,
        detail="Only https://, http://, ssh://, or SCP-style git@host:owner/repo URLs are allowed.",
    )


def _infer_repo_name_from_url(url: str) -> str:
    if "://" in url:
        raw_path = urlparse(url).path
    elif ":" in url:
        raw_path = url.split(":", 1)[1]
    else:
        raw_path = url
    parts = [p for p in raw_path.split("/") if p]
    if not parts:
        raise HTTPException(
            status_code=400, detail="Could not infer repository folder name from URL."
        )
    candidate = parts[-1]
    if candidate.endswith(".git"):
        candidate = candidate[:-4]
    return _validate_project_slug(candidate)


async def _run_git_cmd(
    cwd: Path, *args: str, extra_env: dict[str, str] | None = None, timeout_sec: float = 30.0
) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra_env:
        env.update(extra_env)

    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
        raise RuntimeError(f"git {args[0]} timed out after {timeout_sec:.0f}s")

    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace").strip(),
        stderr_b.decode("utf-8", errors="replace").strip(),
    )


async def _init_git_repo(dest: Path, title: str, description: str) -> None:
    readme = f"# {title}\n"
    if description:
        readme += f"\n{description}\n"
    (dest / "README.md").write_text(readme, encoding="utf-8")
    (dest / ".gitignore").write_text(_STARTER_GITIGNORE, encoding="utf-8")

    rc, _, err = await _run_git_cmd(dest, "init", "-b", "main")
    if rc != 0:
        rc2, _, err2 = await _run_git_cmd(dest, "init")
        if rc2 != 0:
            raise RuntimeError(err2 or err or "git init failed")
        await _run_git_cmd(dest, "symbolic-ref", "HEAD", "refs/heads/main")

    rc, _, err = await _run_git_cmd(dest, "add", "README.md", ".gitignore")
    if rc != 0:
        raise RuntimeError(err or "git add failed")

    _, cfg_name, _ = await _run_git_cmd(dest, "config", "user.name")
    _, cfg_email, _ = await _run_git_cmd(dest, "config", "user.email")
    commit_env: dict[str, str] = {}
    if not cfg_name:
        commit_env["GIT_AUTHOR_NAME"] = "LocalPilot"
        commit_env["GIT_COMMITTER_NAME"] = "LocalPilot"
    if not cfg_email:
        commit_env["GIT_AUTHOR_EMAIL"] = "localpilot@localhost"
        commit_env["GIT_COMMITTER_EMAIL"] = "localpilot@localhost"

    rc, _, err = await _run_git_cmd(
        dest, "commit", "-m", "Initial commit", extra_env=commit_env or None
    )
    if rc != 0:
        raise RuntimeError(err or "git commit failed")


async def _clone_repository(url: str, dest: Path, timeout_sec: float = 120.0) -> None:
    rc, out, err = await _run_git_cmd(
        dest.parent, "clone", "--", url, str(dest), timeout_sec=timeout_sec
    )
    if rc != 0:
        raise RuntimeError(err or out or f"git clone exited with code {rc}")


@router.get("", response_model=list[ProjectRecord])
async def list_projects(request: Request) -> list[ProjectRecord]:
    settings, db, session_manager = _get_deps(request)
    projects = await db.list_projects()
    sessions = await db.list_sessions()
    total_counts: dict[str, int] = {}
    active_counts: dict[str, int] = {}
    for s in sessions:
        total_counts[s.project_id] = total_counts.get(s.project_id, 0) + 1
        if session_manager.is_running(s.id):
            active_counts[s.project_id] = active_counts.get(s.project_id, 0) + 1

    protect = settings.has_target_project_dir
    return [
        await _enrich_project(p, total_counts, active_counts, protect_default=protect)
        for p in projects
    ]


@router.get("/discover", response_model=DiscoverProjectsResponse)
async def discover_projects(request: Request) -> DiscoverProjectsResponse:
    settings, db, _ = _get_deps(request)
    base_dir = settings.project_base_path
    allowed_roots = settings.allowed_project_root_paths
    allowed_strs = [str(r) for r in allowed_roots]

    if not base_dir.exists() or not base_dir.is_dir():
        return DiscoverProjectsResponse(
            base_dir=str(base_dir),
            exists=False,
            allowed_roots=allowed_strs,
            candidates=[],
        )

    projects = await db.list_projects()
    registered_paths = {str(Path(p.path).expanduser().resolve()) for p in projects}

    candidates: list[ProjectCandidate] = []
    try:
        entries = sorted(base_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        entries = []

    for entry in entries:
        if len(candidates) >= _DISCOVER_LIMIT:
            break
        if entry.name.startswith("."):
            continue
        try:
            if not entry.is_dir():
                continue
            resolved = entry.resolve()
        except OSError:
            continue
        if resolved in _FORBIDDEN_SYSTEM_PATHS:
            continue
        if allowed_roots and not any(resolved.is_relative_to(r) for r in allowed_roots):
            continue
        candidates.append(
            ProjectCandidate(
                name=entry.name,
                path=str(resolved),
                is_git_repo=(entry / ".git").exists(),
                already_registered=str(resolved) in registered_paths,
            )
        )

    return DiscoverProjectsResponse(
        base_dir=str(base_dir),
        exists=True,
        allowed_roots=allowed_strs,
        candidates=candidates,
    )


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
    return await _enrich_project(
        created, {}, {}, protect_default=settings.has_target_project_dir
    )


@router.post("/init", response_model=ProjectRecord, status_code=status.HTTP_201_CREATED)
async def init_project(request: Request, body: InitProjectRequest) -> ProjectRecord:
    settings, db, _ = _get_deps(request)
    base_dir = _validate_base_dir(settings)
    slug = _validate_project_slug(body.name)

    dest = (base_dir / slug).resolve()
    if dest.parent != base_dir:
        raise HTTPException(status_code=400, detail="Project destination escapes base directory.")
    if dest.exists():
        raise HTTPException(status_code=409, detail=f"Directory already exists: {dest}")
    if await db.get_project_by_path(str(dest)) is not None:
        raise HTTPException(status_code=409, detail=f"Project already registered: {dest}")

    base_dir.mkdir(parents=True, exist_ok=True)
    dest.mkdir(parents=False, exist_ok=False)

    display_name = (body.display_name or "").strip() or slug
    description = body.description.strip()
    if body.init_git:
        try:
            await _init_git_repo(dest, display_name, description)
        except Exception as exc:
            shutil.rmtree(dest, ignore_errors=True)
            raise HTTPException(
                status_code=500, detail=f"Failed to initialize Git repository: {exc}"
            ) from exc

    created = await db.create_project(
        name=display_name,
        path=str(dest),
        description=description,
    )
    return await _enrich_project(
        created, {}, {}, protect_default=settings.has_target_project_dir
    )


@router.post("/clone", response_model=ProjectRecord, status_code=status.HTTP_201_CREATED)
async def clone_project(request: Request, body: CloneProjectRequest) -> ProjectRecord:
    settings, db, _ = _get_deps(request)
    base_dir = _validate_base_dir(settings)
    url = _validate_git_url(body.url)
    slug = (
        _validate_project_slug(body.name)
        if body.name and body.name.strip()
        else _infer_repo_name_from_url(url)
    )

    dest = (base_dir / slug).resolve()
    if dest.parent != base_dir:
        raise HTTPException(status_code=400, detail="Clone destination escapes base directory.")
    if dest.exists():
        raise HTTPException(status_code=409, detail=f"Directory already exists: {dest}")
    if await db.get_project_by_path(str(dest)) is not None:
        raise HTTPException(status_code=409, detail=f"Project already registered: {dest}")

    base_dir.mkdir(parents=True, exist_ok=True)
    try:
        await _clone_repository(url, dest)
    except Exception as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"git clone failed: {exc}") from exc

    display_name = (body.display_name or "").strip() or slug
    created = await db.create_project(
        name=display_name,
        path=str(dest),
        description=body.description.strip(),
    )
    return await _enrich_project(
        created, {}, {}, protect_default=settings.has_target_project_dir
    )


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(request: Request, project_id: str) -> None:
    settings, db, session_manager = _get_deps(request)
    project = await db.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if project.is_default and settings.has_target_project_dir:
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
