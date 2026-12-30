"""Dev-server preview URL detection (Tailscale / LAN aware) and background process registry."""

from __future__ import annotations

import asyncio
import os
import re
import signal
from dataclasses import dataclass, field
from typing import Any

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# Explicit URLs logged by Vite, Uvicorn/FastAPI, Next.js, Nuxt, Astro, Flask, Django, CRA, Webpack
_URL_PORT_RE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]|\d{1,3}(?:\.\d{1,3}){3}):(\d{2,5})(/[^\s\"'<>)]*)?",
    re.IGNORECASE,
)

# Listening phrases logged by Node/Express, Go, Python http.server, etc.
_LISTENING_PORT_RE = re.compile(
    r"(?:listening(?:\s+on)?|serving\s+http(?:\s+on)?|running\s+on|started\s+(?:server\s+)?on|bound\s+to)[^\n]{0,60}?(?:port\s+|:)(\d{2,5})\b",
    re.IGNORECASE,
)


def strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


def extract_ports_from_text(text: str) -> list[tuple[int, str]]:
    """Return deduplicated list of (port, path) tuples detected in command output."""
    cleaned = strip_ansi(text)
    found: dict[int, str] = {}

    for match in _URL_PORT_RE.finditer(cleaned):
        port = int(match.group(1))
        if not (1 <= port <= 65535):
            continue
        raw_path = match.group(2) or "/"
        # Strip trailing punctuation that often wraps URLs in logs
        raw_path = raw_path.rstrip(".,;:")
        if not raw_path.startswith("/"):
            raw_path = "/" + raw_path
        found.setdefault(port, raw_path)

    for match in _LISTENING_PORT_RE.finditer(cleaned):
        port = int(match.group(1))
        if 1 <= port <= 65535:
            found.setdefault(port, "/")

    return list(found.items())


def build_preview_item(
    command_log_id: str,
    port: int,
    path: str = "/",
    *,
    tailscale_host: str = "",
    preview_scheme: str = "http",
    is_background: bool = False,
    active: bool = True,
) -> dict[str, Any]:
    """Build a serializable preview item dict for DB storage and SSE delivery."""
    scheme = (preview_scheme or "http").strip().lower()
    if scheme not in ("http", "https"):
        scheme = "http"
    clean_path = path if path.startswith("/") else f"/{path}"
    clean_host = (tailscale_host or "").strip().strip("/")
    url = f"{scheme}://{clean_host}:{port}{clean_path}" if clean_host else ""
    return {
        "command_log_id": command_log_id,
        "port": port,
        "url": url,
        "local_url": f"http://localhost:{port}{clean_path}",
        "scheme": scheme,
        "path": clean_path,
        "is_background": is_background,
        "active": active,
    }


async def terminate_process_group(proc: asyncio.subprocess.Process) -> None:
    """Terminate a subprocess and its entire POSIX process group safely."""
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


@dataclass
class RunningBackgroundCommand:
    command_log_id: str
    session_id: str
    proc: asyncio.subprocess.Process
    monitor_task: asyncio.Task[None] | None = None
    preview_urls: list[dict[str, Any]] = field(default_factory=list)


class PreviewProcessManager:
    """Tracks long-running background dev servers started via run_command(background=True)."""

    def __init__(self) -> None:
        self._procs: dict[str, RunningBackgroundCommand] = {}

    def register(
        self,
        command_log_id: str,
        session_id: str,
        proc: asyncio.subprocess.Process,
        monitor_task: asyncio.Task[None] | None = None,
    ) -> RunningBackgroundCommand:
        entry = RunningBackgroundCommand(
            command_log_id=command_log_id,
            session_id=session_id,
            proc=proc,
            monitor_task=monitor_task,
        )
        self._procs[command_log_id] = entry
        return entry

    def record_preview(self, command_log_id: str, item: dict[str, Any]) -> None:
        entry = self._procs.get(command_log_id)
        if entry is None:
            return
        if not any(p.get("port") == item.get("port") for p in entry.preview_urls):
            entry.preview_urls.append(item)

    def remove(self, command_log_id: str) -> None:
        self._procs.pop(command_log_id, None)

    def is_active(self, command_log_id: str) -> bool:
        entry = self._procs.get(command_log_id)
        return entry is not None and entry.proc.returncode is None

    def count_active_for_session(self, session_id: str) -> int:
        return sum(
            1
            for entry in self._procs.values()
            if entry.session_id == session_id and entry.proc.returncode is None
        )

    def list_active_for_session(self, session_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for entry in self._procs.values():
            if entry.session_id == session_id and entry.proc.returncode is None:
                for p in entry.preview_urls:
                    items.append({**p, "active": True})
        return items

    async def stop(self, command_log_id: str) -> bool:
        entry = self._procs.get(command_log_id)
        if entry is None:
            return False
        await terminate_process_group(entry.proc)
        task = entry.monitor_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        self._procs.pop(command_log_id, None)
        return True

    async def stop_all(self) -> None:
        ids = list(self._procs.keys())
        for log_id in ids:
            try:
                await self.stop(log_id)
            except Exception:
                self._procs.pop(log_id, None)
