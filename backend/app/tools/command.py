"""Shell command execution tool with streaming logs, preview URL detection, background mode, and tail-N LLM output trimming."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from app.db import Database
from app.event_bus import DeltaBatcher, EventBus
from app.models import CommandLogRecord, CommandStatus
from app.preview_detector import (
    PreviewProcessManager,
    build_preview_item,
    extract_ports_from_text,
    terminate_process_group,
)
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
    background: bool = False,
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
            "background": bool(background),
        },
        None,
    )


async def _detect_and_emit_previews(
    *,
    chunk_text: str,
    rolling_tail: str,
    detected_ports: set[int],
    preview_items: list[dict[str, Any]],
    db: Database,
    event_bus: EventBus,
    session_id: str,
    log_id: str,
    tailscale_host: str,
    preview_scheme: str,
    is_background: bool,
    preview_manager: PreviewProcessManager | None,
    first_detected_event: asyncio.Event | None = None,
) -> str:
    combined = rolling_tail + chunk_text
    # Keep a bounded sliding window so URLs split across chunk boundaries are still matched
    new_tail = combined[-600:]
    new_hits = extract_ports_from_text(combined)
    added = False
    for port, path in new_hits:
        if port in detected_ports:
            continue
        detected_ports.add(port)
        item = build_preview_item(
            log_id,
            port,
            path,
            tailscale_host=tailscale_host,
            preview_scheme=preview_scheme,
            is_background=is_background,
            active=is_background,
        )
        preview_items.append(item)
        if preview_manager is not None and is_background:
            preview_manager.record_preview(log_id, item)
        await event_bus.publish(session_id, "preview_url_detected", item)
        added = True
        if first_detected_event is not None:
            first_detected_event.set()
    if added:
        await db.append_command_preview_urls(log_id, preview_items)
    return new_tail


async def execute_command(
    db: Database,
    event_bus: EventBus,
    session_id: str,
    approval_id: str | None,
    preview: dict[str, Any],
    tail_lines: int = 100,
    *,
    preview_manager: PreviewProcessManager | None = None,
    tailscale_host: str = "",
    preview_scheme: str = "http",
    startup_wait_sec: float = 8.0,
) -> tuple[str, CommandLogRecord]:
    """Execute an approved shell command inside its validated workdir and stream output.

    When preview['background'] is True, keeps the process running in PreviewProcessManager,
    waits briefly for dev-server port detection, and returns control to the agent loop.
    """
    command = str(preview["command"])
    rel_workdir = str(preview["workdir"])
    abs_workdir = str(preview["abs_workdir"])
    timeout_sec = float(preview["timeout_sec"])
    is_background = bool(preview.get("background", False))

    log_rec = await db.create_command_log(
        session_id=session_id,
        command=command,
        workdir=rel_workdir,
        approval_id=approval_id,
        is_background=is_background,
    )
    await event_bus.publish(
        session_id,
        "command_started",
        {
            "command_log_id": log_rec.id,
            "approval_id": approval_id,
            "command": command,
            "workdir": rel_workdir,
            "is_background": is_background,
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

    if is_background:
        return await _execute_background_command(
            db=db,
            event_bus=event_bus,
            session_id=session_id,
            log_rec=log_rec,
            command=command,
            rel_workdir=rel_workdir,
            abs_workdir=abs_workdir,
            batcher=batcher,
            tail_lines=tail_lines,
            preview_manager=preview_manager,
            tailscale_host=tailscale_host,
            preview_scheme=preview_scheme,
            startup_wait_sec=startup_wait_sec,
        )

    output_buf = bytearray()
    truncated_storage = False
    status = CommandStatus.COMPLETED
    exit_code: int | None = None
    proc: asyncio.subprocess.Process | None = None
    detected_ports: set[int] = set()
    preview_items: list[dict[str, Any]] = []
    rolling_tail = ""

    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=abs_workdir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )

        async def _read_stream() -> None:
            nonlocal truncated_storage, rolling_tail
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
                decoded = chunk.decode("utf-8", errors="replace")
                await batcher.add(decoded)
                rolling_tail = await _detect_and_emit_previews(
                    chunk_text=decoded,
                    rolling_tail=rolling_tail,
                    detected_ports=detected_ports,
                    preview_items=preview_items,
                    db=db,
                    event_bus=event_bus,
                    session_id=session_id,
                    log_id=log_rec.id,
                    tailscale_host=tailscale_host,
                    preview_scheme=preview_scheme,
                    is_background=False,
                    preview_manager=preview_manager,
                )

        await asyncio.wait_for(
            asyncio.gather(_read_stream(), proc.wait()),
            timeout=timeout_sec,
        )
        exit_code = proc.returncode
        status = CommandStatus.COMPLETED if exit_code == 0 else CommandStatus.FAILED

    except asyncio.TimeoutError:
        status = CommandStatus.TIMED_OUT
        if proc is not None:
            await terminate_process_group(proc)
            exit_code = proc.returncode
        timeout_note = f"\n[Command timed out after {timeout_sec:.0f}s]\n"
        output_buf.extend(timeout_note.encode("utf-8"))
        await batcher.add(timeout_note)

    except asyncio.CancelledError:
        status = CommandStatus.CANCELLED
        if proc is not None:
            await terminate_process_group(proc)
            exit_code = proc.returncode
        cancel_note = "\n[Command cancelled]\n"
        output_buf.extend(cancel_note.encode("utf-8"))
        await batcher.add(cancel_note)
        await batcher.flush()
        full_out = output_buf.decode("utf-8", errors="replace")
        if truncated_storage:
            full_out += "\n[Output capped at 512KB in log storage]\n"
        llm_tail = trim_output_tail(full_out, tail_lines)
        await db.update_command_log(log_rec.id, status, exit_code, full_out, llm_tail)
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

    preview_note = ""
    if preview_items:
        ports = ", ".join(str(p["port"]) for p in preview_items)
        preview_note = f"\nDetected Preview Ports: {ports}"

    llm_result = (
        f"Command: {command}\n"
        f"Workdir: {rel_workdir}\n"
        f"Status: {final_rec.status.value} (exit_code={final_rec.exit_code})"
        f"{preview_note}\n"
        f"Output:\n{llm_tail}"
    )
    return llm_result, final_rec


async def _execute_background_command(
    *,
    db: Database,
    event_bus: EventBus,
    session_id: str,
    log_rec: CommandLogRecord,
    command: str,
    rel_workdir: str,
    abs_workdir: str,
    batcher: DeltaBatcher,
    tail_lines: int,
    preview_manager: PreviewProcessManager | None,
    tailscale_host: str,
    preview_scheme: str,
    startup_wait_sec: float,
) -> tuple[str, CommandLogRecord]:
    output_buf = bytearray()
    truncated_storage = False
    detected_ports: set[int] = set()
    preview_items: list[dict[str, Any]] = []
    rolling_tail = ""
    first_port_event = asyncio.Event()
    exited_event = asyncio.Event()

    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=abs_workdir,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )

    async def _monitor() -> None:
        nonlocal truncated_storage, rolling_tail
        status = CommandStatus.COMPLETED
        exit_code: int | None = None
        last_db_flush = time.monotonic()
        try:
            assert proc.stdout is not None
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
                decoded = chunk.decode("utf-8", errors="replace")
                await batcher.add(decoded)
                rolling_tail = await _detect_and_emit_previews(
                    chunk_text=decoded,
                    rolling_tail=rolling_tail,
                    detected_ports=detected_ports,
                    preview_items=preview_items,
                    db=db,
                    event_bus=event_bus,
                    session_id=session_id,
                    log_id=log_rec.id,
                    tailscale_host=tailscale_host,
                    preview_scheme=preview_scheme,
                    is_background=True,
                    preview_manager=preview_manager,
                    first_detected_event=first_port_event,
                )
                now = time.monotonic()
                if now - last_db_flush >= 0.8:
                    last_db_flush = now
                    await db.update_command_output(
                        log_rec.id, output_buf.decode("utf-8", errors="replace")
                    )
            await proc.wait()
            exit_code = proc.returncode
            status = CommandStatus.COMPLETED if exit_code == 0 else CommandStatus.FAILED
        except asyncio.CancelledError:
            status = CommandStatus.CANCELLED
            await terminate_process_group(proc)
            exit_code = proc.returncode
            note = "\n[Background server stopped]\n"
            output_buf.extend(note.encode("utf-8"))
            await batcher.add(note)
        except Exception as exc:  # pragma: no cover - defensive
            status = CommandStatus.FAILED
            note = f"\n[Background execution error: {exc}]\n"
            output_buf.extend(note.encode("utf-8"))
            await batcher.add(note)
        finally:
            await batcher.flush()
            for item in preview_items:
                item["active"] = False
            if preview_items:
                await db.append_command_preview_urls(log_rec.id, preview_items)
            full_out = output_buf.decode("utf-8", errors="replace")
            if truncated_storage:
                full_out += "\n[Output capped at 512KB in log storage]\n"
            llm_tail = trim_output_tail(full_out, tail_lines)
            await db.update_command_log(log_rec.id, status, exit_code, full_out, llm_tail)
            if preview_manager is not None:
                preview_manager.remove(log_rec.id)
            exited_event.set()
            await event_bus.publish(
                session_id,
                "command_finished",
                {
                    "command_log_id": log_rec.id,
                    "status": status.value,
                    "exit_code": exit_code,
                    "is_background": True,
                },
            )

    monitor_task = asyncio.create_task(_monitor(), name=f"localpilot-bg-{log_rec.id[:8]}")
    if preview_manager is not None:
        preview_manager.register(log_rec.id, session_id, proc, monitor_task)

    # Wait briefly for a preview port or early exit
    wait_tasks = [
        asyncio.create_task(first_port_event.wait()),
        asyncio.create_task(exited_event.wait()),
    ]
    done, pending = await asyncio.wait(
        wait_tasks,
        timeout=max(0.5, startup_wait_sec),
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    # If a port appeared, give output a brief settle window to flush additional URL lines
    if first_port_event.is_set() and not exited_event.is_set():
        await asyncio.sleep(0.4)

    await batcher.flush()
    current_out = output_buf.decode("utf-8", errors="replace")
    if not exited_event.is_set():
        await db.update_command_output(log_rec.id, current_out)

    current_rec = await db.get_command_log(log_rec.id) or log_rec
    llm_tail = trim_output_tail(current_out, tail_lines)

    if exited_event.is_set():
        llm_result = (
            f"Background Command: {command}\n"
            f"Workdir: {rel_workdir}\n"
            f"Status: {current_rec.status.value} (exit_code={current_rec.exit_code})\n"
            f"Output:\n{llm_tail}"
        )
        return llm_result, current_rec

    preview_lines = []
    for item in preview_items:
        target = item["url"] or item["local_url"]
        preview_lines.append(f"- Port {item['port']}: {target}")
    preview_summary = (
        "\nDetected Preview URLs:\n" + "\n".join(preview_lines)
        if preview_lines
        else "\nNo listening port detected yet (still running; check Terminal tab)."
    )
    llm_result = (
        f"Background server started and is RUNNING (command_log_id={log_rec.id}).\n"
        f"Command: {command}\n"
        f"Workdir: {rel_workdir}"
        f"{preview_summary}\n"
        f"Startup Output:\n{llm_tail}\n"
        "The user can open or stop this server from the Terminal tab or Chat preview banner."
    )
    return llm_result, current_rec
