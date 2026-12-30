"""Tests for path security and the 6 LocalPilot tools."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.db import Database
from app.event_bus import EventBus
from app.models import CommandStatus
from app.security import PathSecurityError, resolve_safe_path
from app.tools.command import execute_command, prepare_command
from app.tools.edit import apply_edit, prepare_edit
from app.tools.files import grep_search, list_files, read_file
from app.tools.plan import update_plan


def test_path_traversal_and_git_dir_blocked(target_repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    with pytest.raises(PathSecurityError):
        resolve_safe_path(target_repo, "../outside.txt", allow_missing=True)

    with pytest.raises(PathSecurityError):
        resolve_safe_path(target_repo, str(outside), allow_missing=True)

    with pytest.raises(PathSecurityError):
        resolve_safe_path(target_repo, ".git/config", allow_missing=True)

    # Symlink escape
    link = target_repo / "escape_link"
    os.symlink(outside, link)
    with pytest.raises(PathSecurityError):
        resolve_safe_path(target_repo, "escape_link", allow_missing=False)


def test_list_files_excludes_gitignored(target_repo: Path) -> None:
    output = list_files(target_repo)
    lines = output.splitlines()
    assert "app.py" in lines
    assert "README.md" in lines
    assert ".env" not in lines
    assert "ignored.log" not in lines
    assert "node_modules/" not in lines
    assert ".git/" not in lines
    assert ".git" not in lines


async def test_grep_search_rg_and_python_fallback(target_repo: Path) -> None:
    res_rg = await grep_search(target_repo, "def greet")
    assert "app.py:1:def greet" in res_rg
    assert "keep-me" not in res_rg

    res_py = await grep_search(target_repo, "def greet", force_python_fallback=True)
    assert "app.py:1:def greet" in res_py

    no_match_rg = await grep_search(target_repo, "nonexistent_token_xyz")
    assert no_match_rg == "No matches found."

    no_match_py = await grep_search(
        target_repo, "nonexistent_token_xyz", force_python_fallback=True
    )
    assert no_match_py == "No matches found."


def test_read_file_line_slice_and_binary_rejection(target_repo: Path) -> None:
    text = read_file(target_repo, "app.py", start_line=1, end_line=2)
    assert "1 | def greet" in text
    assert "2 |     return f'Hello, {name}!'" in text
    assert "3 |" not in text

    (target_repo / "blob.bin").write_bytes(b"\x89PNG\x00\x01\x02")
    bin_res = read_file(target_repo, "blob.bin")
    assert "binary file" in bin_res.lower()


def test_edit_file_validation_and_create(target_repo: Path) -> None:
    # 0-match returns corrective message (not exception)
    prop, err = prepare_edit(target_repo, "app.py", old_str="does not exist", new_str="x")
    assert prop is None
    assert err is not None and "NOT found" in err

    # Multi-match returns line numbers
    prop, err = prepare_edit(target_repo, "app.py", old_str="return 1", new_str="return 2")
    assert prop is None
    assert err is not None and "matched 2 locations" in err
    assert "5" in err and "8" in err

    # Unique match succeeds
    prop, err = prepare_edit(
        target_repo,
        "app.py",
        old_str="Hello, {name}!",
        new_str="Hi, {name}!",
    )
    assert err is None and prop is not None
    assert "+    return f'Hi, {name}!'" in prop.diff
    ok, summary = apply_edit(target_repo, prop)
    assert ok and "Edited 'app.py'" in summary
    assert "Hi, {name}!" in (target_repo / "app.py").read_text(encoding="utf-8")

    # Create new file
    prop_new, err_new = prepare_edit(
        target_repo,
        "src/new_mod.py",
        old_str="",
        new_str="VALUE = 42\n",
        create_if_missing=True,
    )
    assert err_new is None and prop_new is not None and prop_new.is_new_file
    ok, _ = apply_edit(target_repo, prop_new)
    assert ok
    assert (target_repo / "src" / "new_mod.py").read_text(encoding="utf-8") == "VALUE = 42\n"


async def test_update_plan_and_command_tail_trim(tmp_path: Path, target_repo: Path) -> None:
    data_dir = tmp_path / "data"
    db = Database(data_dir / "test.db")
    await db.connect()
    try:
        bus = EventBus(db)
        session = await db.create_session("Test")
        res = await update_plan(db, bus, data_dir, session.id, "# Plan\n- [ ] Task 1\n")
        assert "version 1" in res
        mirror = data_dir / "sessions" / session.id / "implementation_plan.md"
        assert mirror.is_file()
        assert "Task 1" in mirror.read_text(encoding="utf-8")

        preview, err = prepare_command(
            target_repo,
            "python3 -c \"for i in range(1, 21): print(f'line-{i}')\"",
            workdir=".",
            timeout_sec=5,
        )
        assert err is None and preview is not None
        llm_result, log_rec = await execute_command(
            db, bus, session.id, None, preview, tail_lines=5
        )
        assert log_rec.status == CommandStatus.COMPLETED
        assert log_rec.exit_code == 0
        # Full output stored in DB log
        assert "line-1\n" in log_rec.output
        assert "line-20" in log_rec.output
        # LLM output trimmed to last 5 lines
        assert "Output truncated: showing last 5 of 20 lines" in llm_result
        assert "line-20" in llm_result
        assert "line-1\n" not in llm_result

        # Timeout test
        timeout_preview, err2 = prepare_command(
            target_repo,
            "python3 -c \"import time; time.sleep(5)\"",
            timeout_sec=1,
        )
        assert err2 is None and timeout_preview is not None
        _, timeout_log = await execute_command(
            db, bus, session.id, None, timeout_preview, tail_lines=5
        )
        assert timeout_log.status == CommandStatus.TIMED_OUT
    finally:
        await db.close()
