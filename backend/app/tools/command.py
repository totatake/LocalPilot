"""Shell command execution tool with streaming logs and tail-N LLM output trimming."""

from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path
from typing import Any

from app.db import Database
from app.event_bus import DeltaBatcher, EventBus
from app.models import CommandLogRecord, CommandStatus
from app.security import (
    PathSecurityError,
    analyze_command_warnings,
    relative_posix,
    resolve_safe_path,
)

MAX_STORED_OUTPUT_BYTES = 512 * 1024


def trim_output_tail(output: str, tail_lines: int) -> str:
    """Trim output to the last tail_lines lines for LLM context economy."""
    if not output:
        return "(no output)"
    lines = output.splitlines()
    total = len(lines)
    if total <= tail_lines:
        return output
    omitted = total - tail_lines
    tail = "\n".join(lines[-tail_lines:])
    return f"[Output truncated: showing last {tail_lines} of {total} lines ({omitted} earlier lines omitted)]\n{tail}"


def prepare_command(
    target_root: Path,
    command: str,
    workdir: str = ".",
    timeout_sec: float | None = None,
    default_timeout_sec: float = 60.0,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate workdir and prepare approval card preview for run_command."""
    if not isinstance(command, str) or not command.strip():
        return None, "Error: 'command' must be a non-empty string."

    try:
        abs_workdir = resolve_safe_path(
            target_root, workdir or ".", allow_missing=False, forbid_git_dir=True
        )
    except (PathSecurityError, FileNotFoundError) as exc:
        return None, f"Error: Invalid workdir '{workdir}': {exc}"

    if not abs_workdir.is_dir():
        return None, f"Error: workdir '{workdir}' is not a directory."

    rel_workdir = relative_posix(target_root, abs_workdir)
    effective_timeout = float(timeout_sec) if timeout_sec else float(default_timeout_sec)
    effective_timeout = max(1.0, min(effective_timeout, 600.0))

    warnings = analyze_command_warnings(command, target_root)
    return (
        {
            "command": command,
            "workdir": rel_workdir,
            "abs_workdir": str(abs_workdir),
            "timeout_sec": effective_timeout,
            "warnings": warnings,
        },
        None,
    )


async def _terminate_process_group(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except asyncio.TimeoutError:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            pass


async def execute_command(
    db: Database,
    event_bus: EventBus,
    session_id: str,
    approval_id: str | None,
    preview: dict[str, Any],
    tail_lines: int = 100,
) -> tuple[str, CommandLogRecord]:
    """Execute an approved shell command inside its validated workdir and stream output."""
    command = str(preview["command"])
    rel_workdir = str(preview["workdir"])
    abs_workdir = str(preview["abs_workdir"])
    timeout_sec = float(preview["timeout_sec"])

    log_rec = await db.create_command_log(
        session_id=session_id,
        command=command,
        workdir=rel_workdir,
        approval_id=approval_id,
    )
    await event_bus.publish(
        session_id,
        "command_started",
        {
            "command_log_id": log_rec.id,
            "approval_id": approval_id,
            "command": command,
            "workdir": rel_workdir,
        },
    )

    batcher = DeltaBatcher(
        event_bus,
        session_id,
        "command_output",
        extra_payload={"command_log_id": log_rec.id},
        flush_interval_sec=0.15,
        flush_char_threshold=200,
    )

    output_buf = bytearray()
    truncated_storage = False
    status = CommandStatus.COMPLETED
    exit_code: int | None = None
    proc: asyncio.subprocess.Process | None = None

    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=abs_workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )

        async def _read_stream() -> None:
            nonlocal truncated_storage
            assert proc is not None and proc.stdout is not None
            while True:
                chunk = await proc.stdout.read(2048)
                if not chunk:
                    break
                if len(output_buf) < MAX_STORED_OUTPUT_BYTES:
                    remaining = MAX_STORED_OUTPUT_BYTES - len(output_buf)
                    output_buf.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        truncated_storage = True
                else:
                    truncated_storage = True
                await batcher.add(chunk.decode("utf-8", errors="replace"))

        await asyncio.wait_for(
            asyncio.gather(_read_stream(), proc.wait()),
            timeout=timeout_sec,
        )
        exit_code = proc.returncode
        status = CommandStatus.COMPLETED if exit_code == 0 else CommandStatus.FAILED

    except asyncio.TimeoutError:
        status = CommandStatus.TIMED_OUT
        if proc is not None:
            await _terminate_process_group(proc)
            exit_code = proc.returncode
        timeout_note = f"\n[Command timed out after {timeout_sec:.0f}s]\n"
        output_buf.extend(timeout_note.encode("utf-8"))
        await batcher.add(timeout_note)

    except asyncio.CancelledError:
        status = CommandStatus.CANCELLED
        if proc is not None:
            await _terminate_process_group(proc)
            exit_code = proc.returncode
        cancel_note = "\n[Command cancelled]\n"
        output_buf.extend(cancel_note.encode("utf-8"))
        await batcher.add(cancel_note)
        await batcher.flush()
        full_out = output_buf.decode("utf-8", errors="replace")
        if truncated_storage:
            full_out += "\n[Output capped at 512KB in log storage]\n"
        llm_tail = trim_output_tail(full_out, tail_lines)
        updated = await db.update_command_log(log_rec.id, status, exit_code, full_out, llm_tail)
        await event_bus.publish(
            session_id,
            "command_finished",
            {
                "command_log_id": log_rec.id,
                "status": status.value,
                "exit_code": exit_code,
            },
        )
        raise

    except Exception as exc:  # pragma: no cover - defensive
        status = CommandStatus.FAILED
        err_note = f"\n[Execution error: {exc}]\n"
        output_buf.extend(err_note.encode("utf-8"))
        await batcher.add(err_note)

    await batcher.flush()
    full_out = output_buf.decode("utf-8", errors="replace")
    if truncated_storage:
        full_out += "\n[Output capped at 512KB in log storage]\n"

    llm_tail = trim_output_tail(full_out, tail_lines)
    updated = await db.update_command_log(log_rec.id, status, exit_code, full_out, llm_tail)
    final_rec = updated or log_rec

    await event_bus.publish(
        session_id,
        "command_finished",
        {
            "command_log_id": final_rec.id,
            "status": final_rec.status.value,
            "exit_code": final_rec.exit_code,
        },
    )

    llm_result = (
        f"Command: {command}\n"
        f"Workdir: {rel_workdir}\n"
        f"Status: {final_rec.status.value} (exit_code={final_rec.exit_code})\n"
        f"Output:\n{llm_tail}"
    )
    return llm_result, final_rec
