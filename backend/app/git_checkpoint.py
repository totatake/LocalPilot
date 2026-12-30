"""Shadow-ref Git auto-checkpointing, workspace diff, and safe rollback."""

from __future__ import annotations

import asyncio
import difflib
import io
import os
import re
import shutil
import tarfile
import tempfile
from pathlib import Path
from typing import Any

from app.security import PathSecurityError, resolve_safe_path

CHECKPOINT_REF_PREFIX = "refs/local-pilot/checkpoints/"
MAX_UNTRACKED_DIFF_BYTES = 512 * 1024


class GitCheckpointError(RuntimeError):
    """Raised when a Git checkpoint, diff, or rollback operation fails."""


async def _run_git(
    target_root: Path,
    *args: str,
    extra_env: dict[str, str] | None = None,
    check: bool = True,
) -> tuple[int, bytes, bytes]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra_env:
        env.update(extra_env)

    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(target_root),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    stdout, stderr = await proc.communicate()
    rc = proc.returncode or 0
    if check and rc != 0:
        err_msg = stderr.decode("utf-8", errors="replace").strip() or stdout.decode("utf-8", errors="replace").strip()
        raise GitCheckpointError(f"git {' '.join(args)} failed (exit {rc}): {err_msg}")
    return rc, stdout, stderr


async def is_git_repo(target_root: Path) -> bool:
    if not target_root.exists() or not target_root.is_dir():
        return False
    rc, out, _ = await _run_git(target_root, "rev-parse", "--is-inside-work-tree", check=False)
    return rc == 0 and out.decode("utf-8", errors="ignore").strip() == "true"


async def has_head_commit(target_root: Path) -> bool:
    rc, _, _ = await _run_git(target_root, "rev-parse", "--verify", "HEAD", check=False)
    return rc == 0


async def _git_dir_path(target_root: Path) -> Path:
    _, out, _ = await _run_git(target_root, "rev-parse", "--git-dir")
    git_dir = Path(out.decode("utf-8", errors="replace").strip())
    if not git_dir.is_absolute():
        git_dir = (target_root / git_dir).resolve()
    return git_dir


async def create_checkpoint(
    target_root: Path, checkpoint_id: str, reason: str
) -> dict[str, str]:
    """Create a shadow-ref commit snapshot without modifying HEAD or the user's real index."""
    if not await is_git_repo(target_root):
        raise GitCheckpointError(f"Target directory is not a Git repository: {target_root}")

    git_dir = await _git_dir_path(target_root)
    real_index = git_dir / "index"

    tmp_dir = Path(tempfile.mkdtemp(prefix="local-pilot-idx-"))
    tmp_index = tmp_dir / "index"
    try:
        # IMPORTANT: Only copy if real index exists. If repo has no commits/index yet,
        # keep tmp_index absent so git creates a fresh index instead of failing on a 0-byte file.
        if real_index.exists() and real_index.stat().st_size > 0:
            shutil.copy2(real_index, tmp_index)

        git_env = {
            "GIT_INDEX_FILE": str(tmp_index),
            "GIT_AUTHOR_NAME": "LocalPilot",
            "GIT_AUTHOR_EMAIL": "localpilot@localhost",
            "GIT_COMMITTER_NAME": "LocalPilot",
            "GIT_COMMITTER_EMAIL": "localpilot@localhost",
        }

        await _run_git(target_root, "add", "-A", extra_env=git_env)
        _, tree_out, _ = await _run_git(target_root, "write-tree", extra_env=git_env)
        tree_sha = tree_out.decode("utf-8").strip()

        head_rc, head_out, _ = await _run_git(
            target_root, "rev-parse", "--verify", "HEAD", check=False
        )
        commit_args = ["commit-tree", tree_sha]
        if head_rc == 0:
            parent_sha = head_out.decode("utf-8").strip()
            commit_args.extend(["-p", parent_sha])
        commit_args.extend(["-m", reason or f"LocalPilot checkpoint {checkpoint_id}"])

        _, commit_out, _ = await _run_git(target_root, *commit_args, extra_env=git_env)
        commit_sha = commit_out.decode("utf-8").strip()

        git_ref = f"{CHECKPOINT_REF_PREFIX}{checkpoint_id}"
        await _run_git(target_root, "update-ref", git_ref, commit_sha)

        return {
            "git_ref": git_ref,
            "commit_sha": commit_sha,
            "tree_sha": tree_sha,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _count_diff_lines(diff_text: str) -> tuple[int, int]:
    adds = 0
    dels = 0
    for line in diff_text.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            adds += 1
        elif line.startswith("-"):
            dels += 1
    return adds, dels


def _parse_unified_diff(raw_diff: str) -> list[dict[str, Any]]:
    if not raw_diff.strip():
        return []
    chunks = re.split(r"(?=^diff --git )", raw_diff, flags=re.MULTILINE)
    items: list[dict[str, Any]] = []
    for chunk in chunks:
        if not chunk.strip():
            continue
        lines = chunk.splitlines()
        header = lines[0]
        match = re.match(r"^diff --git a/(.*?) b/(.*?)$", header)
        path = match.group(2) if match else header
        status = "modified"
        if any(line.startswith("new file mode") for line in lines[:6]):
            status = "added"
        elif any(line.startswith("deleted file mode") for line in lines[:6]):
            status = "deleted"
        elif any(line.startswith("rename from") for line in lines[:6]):
            status = "renamed"
        elif any("Binary files " in line for line in lines[:10]):
            status = "binary"
        adds, dels = _count_diff_lines(chunk)
        items.append(
            {
                "path": path,
                "status": status,
                "additions": adds,
                "deletions": dels,
                "diff": chunk.rstrip("\n") + "\n",
            }
        )
    return items


def _synthetic_untracked_diff(target_root: Path, rel_path: str) -> dict[str, Any]:
    full_path = resolve_safe_path(target_root, rel_path, allow_missing=False, forbid_git_dir=True)
    size = full_path.stat().st_size
    if size > MAX_UNTRACKED_DIFF_BYTES:
        text = (
            f"diff --git a/{rel_path} b/{rel_path}\n"
            f"new file mode 100644\n"
            f"--- /dev/null\n"
            f"+++ b/{rel_path}\n"
            f"@@ -0,0 +1,1 @@\n"
            f"+[File too large for inline diff preview: {size} bytes]\n"
        )
        return {
            "path": rel_path,
            "status": "added",
            "additions": 0,
            "deletions": 0,
            "diff": text,
        }

    raw_bytes = full_path.read_bytes()
    if b"\x00" in raw_bytes:
        text = (
            f"diff --git a/{rel_path} b/{rel_path}\n"
            f"new file mode 100644\n"
            f"Binary files /dev/null and b/{rel_path} differ\n"
        )
        return {
            "path": rel_path,
            "status": "binary",
            "additions": 0,
            "deletions": 0,
            "diff": text,
        }

    content = raw_bytes.decode("utf-8", errors="replace")
    new_lines = content.splitlines(keepends=True)
    diff_lines = list(
        difflib.unified_diff(
            [],
            new_lines,
            fromfile="/dev/null",
            tofile=f"b/{rel_path}",
            lineterm="\n",
        )
    )
    body = "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in diff_lines
    )
    header = f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\n"
    full_diff = header + body
    adds, dels = _count_diff_lines(full_diff)
    return {
        "path": rel_path,
        "status": "added",
        "additions": adds,
        "deletions": dels,
        "diff": full_diff,
    }


async def get_workspace_diff(target_root: Path) -> dict[str, Any]:
    """Return tracked diff against HEAD plus synthetic diffs for untracked non-ignored files."""
    if not await is_git_repo(target_root):
        return {
            "is_git_repo": False,
            "has_head": False,
            "total_files": 0,
            "total_additions": 0,
            "total_deletions": 0,
            "files": [],
            "raw_diff": "",
            "error": "Target directory is not a Git repository.",
        }

    head_exists = await has_head_commit(target_root)
    if head_exists:
        _, diff_out, _ = await _run_git(target_root, "diff", "--no-color", "HEAD", check=False)
    else:
        _, diff_out, _ = await _run_git(target_root, "diff", "--no-color", check=False)

    tracked_raw = diff_out.decode("utf-8", errors="replace")
    files = _parse_unified_diff(tracked_raw)

    # Include untracked non-ignored files
    _, untracked_out, _ = await _run_git(
        target_root, "ls-files", "--others", "--exclude-standard", "-z", check=False
    )
    untracked_raw = untracked_out.decode("utf-8", errors="replace")
    untracked_files = [p for p in untracked_raw.split("\x00") if p]

    extra_chunks: list[str] = []
    for rel_path in sorted(untracked_files):
        try:
            item = _synthetic_untracked_diff(target_root, rel_path)
        except (PathSecurityError, OSError):
            continue
        files.append(item)
        extra_chunks.append(item["diff"])

    combined_raw_parts = []
    if tracked_raw.strip():
        combined_raw_parts.append(tracked_raw.rstrip("\n") + "\n")
    combined_raw_parts.extend(extra_chunks)
    combined_raw = "\n".join(part.rstrip("\n") for part in combined_raw_parts)
    if combined_raw:
        combined_raw += "\n"

    total_additions = sum(f["additions"] for f in files)
    total_deletions = sum(f["deletions"] for f in files)

    return {
        "is_git_repo": True,
        "has_head": head_exists,
        "total_files": len(files),
        "total_additions": total_additions,
        "total_deletions": total_deletions,
        "files": files,
        "raw_diff": combined_raw,
        "error": None,
    }


def _prune_empty_parents(target_root: Path, start_dir: Path) -> None:
    root = target_root.resolve()
    current = start_dir.resolve()
    while current != root and current.is_relative_to(root):
        try:
            if any(current.iterdir()):
                break
            current.rmdir()
        except OSError:
            break
        current = current.parent


async def rollback_to_checkpoint(target_root: Path, tree_sha: str) -> dict[str, int]:
    """Restore working tree files to a checkpoint tree without deleting .gitignore'd files."""
    if not await is_git_repo(target_root):
        raise GitCheckpointError(f"Target directory is not a Git repository: {target_root}")

    root = target_root.resolve()

    _, current_out, _ = await _run_git(
        root, "ls-files", "--cached", "--others", "--exclude-standard", "-z"
    )
    current_files = {p for p in current_out.decode("utf-8", errors="replace").split("\x00") if p}

    _, target_out, _ = await _run_git(root, "ls-tree", "-r", "--name-only", "-z", tree_sha)
    checkpoint_files = {p for p in target_out.decode("utf-8", errors="replace").split("\x00") if p}

    removed_files = 0
    for rel_path in sorted(current_files - checkpoint_files):
        try:
            full_path = resolve_safe_path(root, rel_path, allow_missing=True, forbid_git_dir=True)
        except PathSecurityError:
            continue
        if full_path.exists() or full_path.is_symlink():
            if full_path.is_dir() and not full_path.is_symlink():
                shutil.rmtree(full_path, ignore_errors=True)
            else:
                full_path.unlink(missing_ok=True)
            removed_files += 1
            _prune_empty_parents(root, full_path.parent)

    restored_files = 0
    if checkpoint_files:
        _, tar_bytes, _ = await _run_git(root, "archive", "--format=tar", tree_sha)
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
            for member in tf.getmembers():
                if not member.name or member.name == ".":
                    continue
                dest = resolve_safe_path(root, member.name, allow_missing=True, forbid_git_dir=True)
                if member.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                elif member.issym():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    # Verify symlink target stays within target_root
                    link_target = Path(member.linkname)
                    resolved_link = (
                        link_target if link_target.is_absolute() else (dest.parent / link_target)
                    ).resolve(strict=False)
                    if not resolved_link.is_relative_to(root):
                        continue
                    if dest.exists() or dest.is_symlink():
                        dest.unlink(missing_ok=True)
                    os.symlink(member.linkname, dest)
                    restored_files += 1
                elif member.isfile():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    data = src.read()
                    if dest.is_symlink():
                        dest.unlink(missing_ok=True)
                    dest.write_bytes(data)
                    if member.mode:
                        # Preserve standard rwx permission bits safely (no setuid/setgid)
                        os.chmod(dest, member.mode & 0o777)
                    restored_files += 1

    return {"restored_files": restored_files, "removed_files": removed_files}


async def get_checkpoint_rollback_diff(target_root: Path, tree_sha: str) -> dict[str, Any]:
    """Compute unified diff showing what rolling back from current working tree to tree_sha changes."""
    if not await is_git_repo(target_root):
        return {
            "is_git_repo": False,
            "has_head": False,
            "total_files": 0,
            "total_additions": 0,
            "total_deletions": 0,
            "files": [],
            "raw_diff": "",
            "error": "Target directory is not a Git repository.",
        }

    root = target_root.resolve()
    git_dir = await _git_dir_path(root)
    real_index = git_dir / "index"
    tmp_dir = Path(tempfile.mkdtemp(prefix="local-pilot-cpdiff-"))
    tmp_index = tmp_dir / "index"
    try:
        if real_index.exists() and real_index.stat().st_size > 0:
            shutil.copy2(real_index, tmp_index)

        git_env = {"GIT_INDEX_FILE": str(tmp_index)}
        await _run_git(root, "add", "-A", extra_env=git_env)
        _, current_tree_out, _ = await _run_git(root, "write-tree", extra_env=git_env)
        current_tree_sha = current_tree_out.decode("utf-8").strip()

        _, diff_out, _ = await _run_git(
            root, "diff", "--no-color", current_tree_sha, tree_sha, check=False
        )
        raw_diff = diff_out.decode("utf-8", errors="replace")
        files = _parse_unified_diff(raw_diff)
        return {
            "is_git_repo": True,
            "has_head": await has_head_commit(root),
            "total_files": len(files),
            "total_additions": sum(f["additions"] for f in files),
            "total_deletions": sum(f["deletions"] for f in files),
            "files": files,
            "raw_diff": raw_diff,
            "error": None,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
