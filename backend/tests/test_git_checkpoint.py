"""Tests for shadow-ref Git auto-checkpoints, diff including untracked files, and rollback."""

from __future__ import annotations

import subprocess
from pathlib import Path

from app.git_checkpoint import (
    CHECKPOINT_REF_PREFIX,
    create_checkpoint,
    get_workspace_diff,
    rollback_to_checkpoint,
)


def _head_sha(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


async def test_shadow_checkpoint_diff_and_rollback_preserves_ignored(target_repo: Path) -> None:
    initial_head = _head_sha(target_repo)
    initial_app = (target_repo / "app.py").read_text(encoding="utf-8")

    # Checkpoint 1: clean initial workspace
    cp1 = await create_checkpoint(target_repo, "cp-1", "before first edit")
    assert cp1["git_ref"] == f"{CHECKPOINT_REF_PREFIX}cp-1"
    # HEAD must NOT move!
    assert _head_sha(target_repo) == initial_head

    # Modify tracked file and add a new untracked file
    (target_repo / "app.py").write_text(initial_app.replace("Hello", "Bonjour"), encoding="utf-8")
    (target_repo / "new_feature.py").write_text("print('hi')\n", encoding="utf-8")

    # Workspace diff must include BOTH modified tracked file and untracked file
    diff_info = await get_workspace_diff(target_repo)
    assert diff_info["is_git_repo"] is True
    paths = {f["path"] for f in diff_info["files"]}
    assert "app.py" in paths
    assert "new_feature.py" in paths

    # Checkpoint 2: after edits (HEAD still unchanged, diff still intact!)
    await create_checkpoint(target_repo, "cp-2", "before second edit")
    assert _head_sha(target_repo) == initial_head
    diff_after_cp2 = await get_workspace_diff(target_repo)
    assert diff_after_cp2["total_files"] == 2

    # Roll back to cp-1
    result = await rollback_to_checkpoint(target_repo, cp1["tree_sha"])
    assert result["removed_files"] >= 1
    assert (target_repo / "app.py").read_text(encoding="utf-8") == initial_app
    assert not (target_repo / "new_feature.py").exists()

    # Ignored files (.env, ignored.log, node_modules/pkg.js) MUST still exist untouched!
    assert (target_repo / ".env").read_text(encoding="utf-8") == "SECRET=keep-me\n"
    assert (target_repo / "ignored.log").exists()
    assert (target_repo / "node_modules" / "pkg.js").exists()

    diff_after_rb = await get_workspace_diff(target_repo)
    assert diff_after_rb["total_files"] == 0
