"""Multi-project registration, discovery, creation, cloning, listing, and deletion endpoints."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import stat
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
    DeleteDirectoryRequest,
    DeleteDirectoryResponse,
    DiscoverProjectsResponse,
    InitProjectRequest,
    ProjectCandidate,
    ProjectRecord,
)
from app.preview_detector import PreviewProcessManager

router = APIRouter(prefix="/api/projects", tags=["projects"])

_REPO_ROOT = Path(__file__).resolve().parents[3]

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


def _get_preview_manager(request: Request) -> PreviewProcessManager | None:
    return getattr(request.app.state, "preview_manager", None)


def _check_deletable_base_child(
    raw_target: Path, settings: Settings
) -> tuple[bool, str | None]:
    base_dir = settings.project_base_path.expanduser().resolve()
    if base_dir in _FORBIDDEN_SYSTEM_PATHS:
        return False, f"Base directory cannot be a system directory: {base_dir}"
    if not base_dir.exists() or not base_dir.is_dir():
        return False, f"Base directory does not exist: {base_dir}"
    if raw_target.parent != base_dir:
        return False, "Only direct child directories under PROJECT_BASE_DIR can be deleted."
    if raw_target.is_symlink():
        return False, "Symbolic links cannot be deleted."
    if not raw_target.exists():
        return False, "Directory not found."
    if not raw_target.is_dir():
        return False, "Target is not a directory."

    resolved = raw_target.resolve()
    if resolved.parent != base_dir:
        return False, "Resolved path escapes PROJECT_BASE_DIR."
    if resolved in _FORBIDDEN_SYSTEM_PATHS or resolved == Path.home().resolve():
        return False, f"Protected directory cannot be deleted: {resolved}"
    if resolved == _REPO_ROOT or _REPO_ROOT.is_relative_to(resolved):
        return False, "LocalPilot repository directory cannot be deleted."
    if settings.data_dir_path.is_relative_to(resolved) or settings.database_file_path.is_relative_to(
        resolved
    ):
        return False, "Directory containing LocalPilot data cannot be deleted."
    if settings.has_target_project_dir and resolved == settings.target_project_path:
        return False, "Configured TARGET_PROJECT_DIR cannot be deleted."

    allowed_roots = settings.allowed_project_root_paths
    if allowed_roots and not any(resolved.is_relative_to(r) for r in allowed_roots):
        return False, "Directory is outside ALLOWED_PROJECT_ROOTS."
    return True, None


def _on_rm_error(func, p: str, _exc: BaseException) -> None:
    try:
        parent = os.path.dirname(p)
        if parent and os.path.exists(parent):
            pmode = os.stat(parent).st_mode
            os.chmod(parent, pmode | stat.S_IWUSR | stat.S_IXUSR)
        if os.path.exists(p):
            mode = os.stat(p).st_mode
            if os.path.isdir(p):
                os.chmod(p, mode | stat.S_IWUSR | stat.S_IXUSR)
            else:
                os.chmod(p, mode | stat.S_IWUSR)
    except OSError:
        pass
    func(p)


def _remove_tree_safe(path: Path) -> None:
    shutil.rmtree(path, onexc=_on_rm_error)


async def _assert_no_active_work_in_path(
    target: Path,
    db: Database,
    session_manager: SessionManager,
    preview_manager: PreviewProcessManager | None,
    project_id: str | None = None,
) -> None:
    sessions = await db.list_sessions()
    for s in sessions:
        matches_project = project_id is not None and s.project_id == project_id
        matches_path = False
        if s.project_path.strip():
            try:
                matches_path = Path(s.project_path).expanduser().resolve() == target
            except OSError:
                matches_path = False
        if not (matches_project or matches_path):
            continue
        if session_manager.is_running(s.id):
            raise HTTPException(
                status_code=409,
                detail="Cannot delete directory while a session is running in it.",
            )
        if preview_manager is not None and preview_manager.count_active_for_session(s.id) > 0:
            raise HTTPException(
                status_code=409,
                detail="Cannot delete directory while a background preview process is running in it.",
            )


async def _enrich_project(
    project: ProjectRecord,
    session_counts: dict[str, int],
    active_counts: dict[str, int],
    *,
    settings: Settings,
    protect_default: bool = True,
) -> ProjectRecord:
    p = Path(project.path)
    exists = p.exists() and p.is_dir()
    git_ok = await is_git_repo(p) if exists else False
    folder_name = p.name
    effective_default = bool(project.is_default and protect_default)
    can_delete_dir = False
    if not effective_default and exists and folder_name:
        base_dir = settings.project_base_path.expanduser().resolve()
        candidate = base_dir / folder_name
        try:
            same_path = p.expanduser().resolve() == candidate.resolve()
        except OSError:
            same_path = False
        if same_path:
            ok, _ = _check_deletable_base_child(candidate, settings)
            can_delete_dir = ok
    return project.model_copy(
        update={
            "folder_name": folder_name,
            "is_default": effective_default,
            "exists": exists,
            "is_git_repo": git_ok,
            "can_delete_directory": can_delete_dir,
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
        await _enrich_project(
            p, total_counts, active_counts, settings=settings, protect_default=protect
        )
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
        can_del, _ = _check_deletable_base_child(entry, settings)
        candidates.append(
            ProjectCandidate(
                name=entry.name,
                path=str(resolved),
                is_git_repo=(entry / ".git").exists(),
                already_registered=str(resolved) in registered_paths,
                can_delete_directory=can_del,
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
        created, {}, {}, settings=settings, protect_default=settings.has_target_project_dir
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
        created, {}, {}, settings=settings, protect_default=settings.has_target_project_dir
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
        created, {}, {}, settings=settings, protect_default=settings.has_target_project_dir
    )


@router.post("/directories/delete", response_model=DeleteDirectoryResponse)
async def delete_project_directory(
    request: Request, body: DeleteDirectoryRequest
) -> DeleteDirectoryResponse:
    """Permanently delete a direct child directory under PROJECT_BASE_DIR after exact-name confirmation."""
    settings, db, session_manager = _get_deps(request)
    slug = _validate_project_slug(body.name)
    if body.confirm_name.strip() != slug:
        raise HTTPException(
            status_code=400,
            detail="Confirmation folder name does not match the target directory.",
        )

    base_dir = _validate_base_dir(settings)
    raw_target = base_dir / slug
    if raw_target.is_symlink():
        raise HTTPException(status_code=400, detail="Symbolic links cannot be deleted.")
    if not raw_target.exists():
        raise HTTPException(status_code=404, detail=f"Directory not found: {raw_target}")

    ok, reason = _check_deletable_base_child(raw_target, settings)
    if not ok:
        raise HTTPException(status_code=400, detail=reason or "Directory cannot be deleted.")

    resolved = raw_target.resolve()
    existing_proj = await db.get_project_by_path(str(resolved))
    if existing_proj is not None and existing_proj.is_default and settings.has_target_project_dir:
        raise HTTPException(status_code=400, detail="Default project directory cannot be deleted.")

    await _assert_no_active_work_in_path(
        resolved,
        db,
        session_manager,
        _get_preview_manager(request),
        existing_proj.id if existing_proj is not None else None,
    )

    async with session_manager.get_project_lock(resolved):
        await asyncio.to_thread(_remove_tree_safe, resolved)
        if existing_proj is not None:
            await db.delete_project(existing_proj.id)

    return DeleteDirectoryResponse(
        deleted=True,
        name=slug,
        path=str(resolved),
        unregistered_project_id=existing_proj.id if existing_proj is not None else None,
    )


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    request: Request,
    project_id: str,
    delete_files: bool = False,
    confirm_name: str = "",
) -> None:
    settings, db, session_manager = _get_deps(request)
    project = await db.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    if project.is_default and settings.has_target_project_dir:
        raise HTTPException(
            status_code=400, detail="Default project cannot be deleted."
        )

    if not delete_files:
        project_sessions = await db.list_sessions(project_id=project_id)
        if any(session_manager.is_running(s.id) for s in project_sessions):
            raise HTTPException(
                status_code=409,
                detail="Cannot delete project while one of its sessions is running.",
            )
        await db.delete_project(project_id)
        return

    project_path_obj = Path(project.path)
    folder_name = project_path_obj.name
    if confirm_name.strip() != folder_name:
        raise HTTPException(
            status_code=400,
            detail="Confirmation folder name does not match the target project directory.",
        )

    base_dir = _validate_base_dir(settings)
    raw_target = base_dir / folder_name
    if project_path_obj.expanduser().resolve() != raw_target.resolve():
        raise HTTPException(
            status_code=400,
            detail="Only direct child directories under PROJECT_BASE_DIR can be deleted from disk.",
        )
    ok, reason = _check_deletable_base_child(raw_target, settings)
    if not ok:
        raise HTTPException(status_code=400, detail=reason or "Directory cannot be deleted.")

    resolved = raw_target.resolve()
    await _assert_no_active_work_in_path(
        resolved,
        db,
        session_manager,
        _get_preview_manager(request),
        project_id,
    )

    async with session_manager.get_project_lock(resolved):
        await asyncio.to_thread(_remove_tree_safe, resolved)
        await db.delete_project(project_id)
