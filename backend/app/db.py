"""Async SQLite persistence layer (WAL mode) for LocalPilot."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import aiosqlite

from app.models import (
    ApprovalRecord,
    ApprovalStatus,
    CheckpointRecord,
    CommandLogRecord,
    CommandStatus,
    MessageRecord,
    ProjectRecord,
    PushSubscriptionRecord,
    SessionDetail,
    SessionState,
    SessionSummary,
    StoredEvent,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT 'default',
    project_path TEXT NOT NULL DEFAULT '',
    model_name TEXT NOT NULL DEFAULT '',
    plan_model_name TEXT,
    max_agent_steps INTEGER,
    context_summary TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    plan_markdown TEXT NOT NULL DEFAULT '',
    plan_version INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    reasoning TEXT NOT NULL DEFAULT '',
    tool_calls_json TEXT,
    tool_call_id TEXT,
    tool_name TEXT,
    is_compressed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoints (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    approval_id TEXT,
    git_ref TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    tree_sha TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_approvals (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    tool_call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    preview_json TEXT NOT NULL,
    status TEXT NOT NULL,
    rejection_reason TEXT,
    checkpoint_id TEXT REFERENCES checkpoints(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS command_logs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    approval_id TEXT REFERENCES tool_approvals(id) ON DELETE SET NULL,
    command TEXT NOT NULL,
    workdir TEXT NOT NULL,
    status TEXT NOT NULL,
    exit_code INTEGER,
    output TEXT NOT NULL DEFAULT '',
    llm_output_tail TEXT NOT NULL DEFAULT '',
    is_background INTEGER NOT NULL DEFAULT 0,
    preview_urls_json TEXT NOT NULL DEFAULT '[]',
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS push_subscriptions (
    id TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, id);
CREATE INDEX IF NOT EXISTS idx_approvals_session_status ON tool_approvals(session_id, status);
CREATE INDEX IF NOT EXISTS idx_checkpoints_session ON checkpoints(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_command_logs_session ON command_logs(session_id, started_at DESC);
"""


async def _table_columns(conn: aiosqlite.Connection, table: str) -> set[str]:
    async with conn.execute(f"PRAGMA table_info({table})") as cur:
        rows = await cur.fetchall()
    return {str(r["name"]) for r in rows}


async def _run_migrations(conn: aiosqlite.Connection) -> None:
    """Safely upgrade pre-existing SQLite databases in place."""
    session_cols = await _table_columns(conn, "sessions")
    session_additions = [
        ("project_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("project_path", "TEXT NOT NULL DEFAULT ''"),
        ("model_name", "TEXT NOT NULL DEFAULT ''"),
        ("plan_model_name", "TEXT"),
        ("max_agent_steps", "INTEGER"),
        ("context_summary", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col_name, col_def in session_additions:
        if col_name not in session_cols:
            await conn.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_def}")

    await conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_id, updated_at DESC)"
    )

    msg_cols = await _table_columns(conn, "messages")
    if "is_compressed" not in msg_cols:
        await conn.execute(
            "ALTER TABLE messages ADD COLUMN is_compressed INTEGER NOT NULL DEFAULT 0"
        )

    event_cols = await _table_columns(conn, "events")
    if "type" not in event_cols and "event_type" in event_cols:
        await conn.execute("ALTER TABLE events RENAME COLUMN event_type TO type")

    cmd_cols = await _table_columns(conn, "command_logs")
    if cmd_cols:
        if "is_background" not in cmd_cols:
            await conn.execute(
                "ALTER TABLE command_logs ADD COLUMN is_background INTEGER NOT NULL DEFAULT 0"
            )
        if "preview_urls_json" not in cmd_cols:
            await conn.execute(
                "ALTER TABLE command_logs ADD COLUMN preview_urls_json TEXT NOT NULL DEFAULT '[]'"
            )


def _row_to_project(row: aiosqlite.Row) -> ProjectRecord:
    return ProjectRecord(
        id=row["id"],
        name=row["name"],
        path=row["path"],
        description=row["description"],
        is_default=bool(row["is_default"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_session_summary(row: aiosqlite.Row) -> SessionSummary:
    return SessionSummary(
        id=row["id"],
        title=row["title"],
        project_id=row["project_id"],
        project_path=row["project_path"],
        model_name=row["model_name"],
        plan_model_name=row["plan_model_name"],
        max_agent_steps=row["max_agent_steps"],
        state=SessionState(row["state"]),
        plan_version=row["plan_version"],
        error_message=row["error_message"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_message(row: aiosqlite.Row) -> MessageRecord:
    tool_calls = json.loads(row["tool_calls_json"]) if row["tool_calls_json"] else None
    return MessageRecord(
        id=row["id"],
        session_id=row["session_id"],
        role=row["role"],
        content=row["content"],
        reasoning=row["reasoning"],
        tool_calls=tool_calls,
        tool_call_id=row["tool_call_id"],
        tool_name=row["tool_name"],
        is_compressed=bool(row["is_compressed"]),
        created_at=row["created_at"],
    )


def _row_to_event(row: aiosqlite.Row) -> StoredEvent:
    return StoredEvent(
        id=row["id"],
        session_id=row["session_id"],
        type=row["type"],
        payload=json.loads(row["payload_json"]),
        created_at=row["created_at"],
    )


def _row_to_approval(row: aiosqlite.Row) -> ApprovalRecord:
    return ApprovalRecord(
        id=row["id"],
        session_id=row["session_id"],
        tool_call_id=row["tool_call_id"],
        tool_name=row["tool_name"],
        arguments=json.loads(row["arguments_json"]),
        preview=json.loads(row["preview_json"]),
        status=ApprovalStatus(row["status"]),
        rejection_reason=row["rejection_reason"],
        checkpoint_id=row["checkpoint_id"],
        created_at=row["created_at"],
        resolved_at=row["resolved_at"],
    )


def _row_to_checkpoint(row: aiosqlite.Row) -> CheckpointRecord:
    return CheckpointRecord(
        id=row["id"],
        session_id=row["session_id"],
        approval_id=row["approval_id"],
        git_ref=row["git_ref"],
        commit_sha=row["commit_sha"],
        tree_sha=row["tree_sha"],
        reason=row["reason"],
        created_at=row["created_at"],
    )


def _row_to_command_log(row: aiosqlite.Row) -> CommandLogRecord:
    raw_previews = row["preview_urls_json"] or "[]"
    try:
        previews = json.loads(raw_previews)
    except json.JSONDecodeError:
        previews = []
    return CommandLogRecord(
        id=row["id"],
        session_id=row["session_id"],
        approval_id=row["approval_id"],
        command=row["command"],
        workdir=row["workdir"],
        status=CommandStatus(row["status"]),
        exit_code=row["exit_code"],
        output=row["output"],
        llm_output_tail=row["llm_output_tail"],
        is_background=bool(row["is_background"]),
        preview_urls=previews if isinstance(previews, list) else [],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


class Database:
    """Persistent async SQLite connection with serialized writes."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(str(self.db_path))
        try:
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA foreign_keys=ON;")
            await conn.execute("PRAGMA busy_timeout=5000;")
            await conn.executescript(SCHEMA_SQL)
            await _run_migrations(conn)
            await conn.commit()
        except Exception:
            await conn.close()
            raise
        self._conn = conn

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected.")
        return self._conn

    # --- Projects ---

    async def ensure_default_project(self, target_path: Path) -> ProjectRecord:
        resolved = str(target_path.expanduser().resolve())
        name = target_path.expanduser().resolve().name or resolved
        now = utc_now_iso()
        async with self._write_lock:
            async with self.conn.execute(
                "SELECT * FROM projects WHERE is_default = 1 LIMIT 1"
            ) as cur:
                row = await cur.fetchone()
            if row is not None:
                if row["path"] != resolved:
                    # Update default project only if the new path isn't already taken
                    async with self.conn.execute(
                        "SELECT id FROM projects WHERE path = ? AND id != ?",
                        (resolved, row["id"]),
                    ) as cur2:
                        conflict = await cur2.fetchone()
                    if conflict is None:
                        await self.conn.execute(
                            "UPDATE projects SET name = ?, path = ?, updated_at = ? WHERE id = ?",
                            (name, resolved, now, row["id"]),
                        )
                        await self.conn.commit()
                async with self.conn.execute(
                    "SELECT * FROM projects WHERE id = ?", (row["id"],)
                ) as cur3:
                    updated = await cur3.fetchone()
                return _row_to_project(updated)

            # No default yet: check if path already exists
            async with self.conn.execute(
                "SELECT * FROM projects WHERE path = ? LIMIT 1", (resolved,)
            ) as cur_p:
                existing = await cur_p.fetchone()
            if existing is not None:
                await self.conn.execute(
                    "UPDATE projects SET is_default = 1, updated_at = ? WHERE id = ?",
                    (now, existing["id"]),
                )
                await self.conn.commit()
                async with self.conn.execute(
                    "SELECT * FROM projects WHERE id = ?", (existing["id"],)
                ) as cur4:
                    updated = await cur4.fetchone()
                return _row_to_project(updated)

            await self.conn.execute(
                """
                INSERT INTO projects (id, name, path, description, is_default, created_at, updated_at)
                VALUES ('default', ?, ?, 'Initial project', 1, ?, ?)
                """,
                (name, resolved, now, now),
            )
            await self.conn.commit()
        return ProjectRecord(
            id="default",
            name=name,
            path=resolved,
            description="Initial project",
            is_default=True,
            created_at=now,
            updated_at=now,
        )

    async def get_default_project(self) -> ProjectRecord | None:
        async with self.conn.execute(
            "SELECT * FROM projects WHERE is_default = 1 LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
        return _row_to_project(row) if row else None

    async def list_projects(self) -> list[ProjectRecord]:
        async with self.conn.execute(
            "SELECT * FROM projects ORDER BY is_default DESC, name ASC"
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_project(r) for r in rows]

    async def get_project(self, project_id: str) -> ProjectRecord | None:
        async with self.conn.execute(
            "SELECT * FROM projects WHERE id = ?", (project_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_project(row) if row else None

    async def get_project_by_path(self, path: str) -> ProjectRecord | None:
        async with self.conn.execute(
            "SELECT * FROM projects WHERE path = ?", (path,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_project(row) if row else None

    async def create_project(
        self,
        name: str,
        path: str,
        description: str = "",
        *,
        is_default: bool = False,
        project_id: str | None = None,
    ) -> ProjectRecord:
        pid = project_id or str(uuid.uuid4())
        now = utc_now_iso()
        clean_name = name.strip() or Path(path).name or path
        clean_desc = description.strip()
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO projects (id, name, path, description, is_default, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, clean_name, path, clean_desc, 1 if is_default else 0, now, now),
            )
            await self.conn.commit()
        return ProjectRecord(
            id=pid,
            name=clean_name,
            path=path,
            description=clean_desc,
            is_default=is_default,
            created_at=now,
            updated_at=now,
        )

    async def delete_project(self, project_id: str) -> bool:
        async with self._write_lock:
            cur = await self.conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            await self.conn.commit()
            return (cur.rowcount or 0) > 0

    async def count_sessions_by_project(self) -> dict[str, int]:
        async with self.conn.execute(
            "SELECT project_id, COUNT(*) AS cnt FROM sessions GROUP BY project_id"
        ) as cur:
            rows = await cur.fetchall()
        return {str(r["project_id"]): int(r["cnt"]) for r in rows}

    # --- Sessions ---

    async def create_session(
        self,
        title: str | None = None,
        *,
        project_id: str = "default",
        project_path: str = "",
        model_name: str = "",
        plan_model_name: str | None = None,
        max_agent_steps: int | None = None,
    ) -> SessionSummary:
        session_id = str(uuid.uuid4())
        now = utc_now_iso()
        clean_title = (title or "").strip() or "New Session"
        clean_project_id = (project_id or "").strip() or "default"
        clean_project_path = (project_path or "").strip()
        clean_model_name = (model_name or "").strip()
        clean_plan_model = (plan_model_name or "").strip() or None
        clean_max_steps = (
            max_agent_steps if (max_agent_steps is not None and max_agent_steps > 0) else None
        )
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO sessions
                    (id, title, project_id, project_path, model_name, plan_model_name, max_agent_steps, context_summary, state, plan_markdown, plan_version, error_message, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, '', 0, NULL, ?, ?)
                """,
                (
                    session_id,
                    clean_title,
                    clean_project_id,
                    clean_project_path,
                    clean_model_name,
                    clean_plan_model,
                    clean_max_steps,
                    SessionState.IDLE.value,
                    now,
                    now,
                ),
            )
            await self.conn.commit()
        return SessionSummary(
            id=session_id,
            title=clean_title,
            project_id=clean_project_id,
            project_path=clean_project_path,
            model_name=clean_model_name,
            plan_model_name=clean_plan_model,
            max_agent_steps=clean_max_steps,
            state=SessionState.IDLE,
            plan_version=0,
            error_message=None,
            created_at=now,
            updated_at=now,
        )

    async def list_sessions(self, project_id: str | None = None) -> list[SessionSummary]:
        if project_id:
            query = "SELECT * FROM sessions WHERE project_id = ? ORDER BY updated_at DESC"
            params: tuple[Any, ...] = (project_id,)
        else:
            query = "SELECT * FROM sessions ORDER BY updated_at DESC"
            params = ()
        async with self.conn.execute(query, params) as cur:
            rows = await cur.fetchall()
        return [_row_to_session_summary(r) for r in rows]

    async def get_last_active_mode(
        self,
        session_id: str,
        *,
        messages: list[MessageRecord] | None = None,
        plan_markdown: str = "",
    ) -> Literal["plan", "execute"] | None:
        async with self.conn.execute(
            """
            SELECT payload_json FROM events
            WHERE session_id = ? AND type = 'state_changed'
            ORDER BY id DESC LIMIT 20
            """,
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            from_state = payload.get("from_state")
            cur_state = payload.get("state")
            if from_state in ("EXECUTING", "WAITING_TOOL_APPROVAL") or cur_state in (
                "EXECUTING",
                "WAITING_TOOL_APPROVAL",
            ):
                return "execute"
            if from_state in ("PLANNING", "WAITING_PLAN_APPROVAL") or cur_state in (
                "PLANNING",
                "WAITING_PLAN_APPROVAL",
            ):
                return "plan"

        if messages is not None:
            if plan_markdown.strip() and any(
                (m.role == "user" and m.content.startswith("Plan approved."))
                or (m.role == "tool" and m.tool_name in ("edit_file", "run_command"))
                for m in messages
            ):
                return "execute"
            if messages:
                return "plan"
        return None

    async def get_session(self, session_id: str) -> SessionDetail | None:
        async with self.conn.execute(
            "SELECT * FROM sessions WHERE id = ?", (session_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        messages = await self.list_messages(session_id)
        pending = await self.get_pending_approval(session_id)
        latest_event_id = await self.get_latest_event_id(session_id)
        last_active_mode = await self.get_last_active_mode(
            session_id,
            messages=messages,
            plan_markdown=row["plan_markdown"],
        )
        return SessionDetail(
            id=row["id"],
            title=row["title"],
            project_id=row["project_id"],
            project_path=row["project_path"],
            model_name=row["model_name"],
            plan_model_name=row["plan_model_name"],
            max_agent_steps=row["max_agent_steps"],
            last_active_mode=last_active_mode,
            context_summary=row["context_summary"],
            state=SessionState(row["state"]),
            plan_markdown=row["plan_markdown"],
            plan_version=row["plan_version"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            messages=messages,
            pending_approval=pending,
            latest_event_id=latest_event_id,
        )

    async def update_session_state(
        self,
        session_id: str,
        state: SessionState,
        error_message: str | None = None,
    ) -> None:
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                """
                UPDATE sessions
                SET state = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (state.value, error_message, now, session_id),
            )
            await self.conn.commit()

    async def update_session_models(
        self,
        session_id: str,
        *,
        model_name: str | None = None,
        plan_model_name: str | None = None,
        clear_plan_model: bool = False,
    ) -> SessionDetail | None:
        now = utc_now_iso()
        async with self._write_lock:
            if model_name is not None:
                await self.conn.execute(
                    "UPDATE sessions SET model_name = ?, updated_at = ? WHERE id = ?",
                    (model_name.strip(), now, session_id),
                )
            if clear_plan_model:
                await self.conn.execute(
                    "UPDATE sessions SET plan_model_name = NULL, updated_at = ? WHERE id = ?",
                    (now, session_id),
                )
            elif plan_model_name is not None:
                await self.conn.execute(
                    "UPDATE sessions SET plan_model_name = ?, updated_at = ? WHERE id = ?",
                    (plan_model_name.strip() or None, now, session_id),
                )
            await self.conn.commit()
        return await self.get_session(session_id)

    async def update_session_settings(
        self,
        session_id: str,
        *,
        max_agent_steps: int | None = None,
        clear_max_agent_steps: bool = False,
    ) -> SessionDetail | None:
        now = utc_now_iso()
        async with self._write_lock:
            if clear_max_agent_steps:
                await self.conn.execute(
                    "UPDATE sessions SET max_agent_steps = NULL, updated_at = ? WHERE id = ?",
                    (now, session_id),
                )
            elif max_agent_steps is not None:
                await self.conn.execute(
                    "UPDATE sessions SET max_agent_steps = ?, updated_at = ? WHERE id = ?",
                    (max_agent_steps, now, session_id),
                )
            await self.conn.commit()
        return await self.get_session(session_id)

    async def update_session_title(self, session_id: str, title: str) -> None:
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (title[:120], now, session_id),
            )
            await self.conn.commit()

    async def update_session_plan(self, session_id: str, plan_markdown: str) -> tuple[int, str]:
        now = utc_now_iso()
        async with self._write_lock:
            async with self.conn.execute(
                "SELECT plan_version FROM sessions WHERE id = ?", (session_id,)
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                raise KeyError(f"Session not found: {session_id}")
            new_version = int(row["plan_version"]) + 1
            await self.conn.execute(
                """
                UPDATE sessions
                SET plan_markdown = ?, plan_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (plan_markdown, new_version, now, session_id),
            )
            await self.conn.commit()
        return new_version, now

    async def delete_session(self, session_id: str) -> bool:
        async with self._write_lock:
            cur = await self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            await self.conn.commit()
            return (cur.rowcount or 0) > 0

    async def recover_interrupted_sessions(self) -> list[str]:
        """Mark active PLANNING/EXECUTING sessions from a previous crash as ERROR."""
        now = utc_now_iso()
        msg = "Server restarted while agent task was running."
        async with self._write_lock:
            async with self.conn.execute(
                "SELECT id FROM sessions WHERE state IN (?, ?)",
                (SessionState.PLANNING.value, SessionState.EXECUTING.value),
            ) as cur:
                rows = await cur.fetchall()
            ids = [str(r["id"]) for r in rows]
            if ids:
                await self.conn.execute(
                    """
                    UPDATE sessions
                    SET state = ?, error_message = ?, updated_at = ?
                    WHERE state IN (?, ?)
                    """,
                    (
                        SessionState.ERROR.value,
                        msg,
                        now,
                        SessionState.PLANNING.value,
                        SessionState.EXECUTING.value,
                    ),
                )
                await self.conn.commit()
        return ids

    # --- Messages ---

    async def add_message(
        self,
        session_id: str,
        role: str,
        content: str = "",
        reasoning: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        tool_name: str | None = None,
    ) -> MessageRecord:
        now = utc_now_iso()
        tc_json = json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None
        async with self._write_lock:
            cur = await self.conn.execute(
                """
                INSERT INTO messages (session_id, role, content, reasoning, tool_calls_json, tool_call_id, tool_name, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, role, content, reasoning, tc_json, tool_call_id, tool_name, now),
            )
            msg_id = int(cur.lastrowid)
            await self.conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id)
            )
            await self.conn.commit()
        return MessageRecord(
            id=msg_id,
            session_id=session_id,
            role=role,
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            created_at=now,
        )

    async def list_messages(self, session_id: str) -> list[MessageRecord]:
        async with self.conn.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY id ASC", (session_id,)
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_message(r) for r in rows]

    async def has_tool_result(self, session_id: str, tool_call_id: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM messages WHERE session_id = ? AND role = 'tool' AND tool_call_id = ? LIMIT 1",
            (session_id, tool_call_id),
        ) as cur:
            return (await cur.fetchone()) is not None

    async def update_session_context_summary(
        self,
        session_id: str,
        summary: str,
        compressed_up_to_message_id: int,
    ) -> None:
        """Persist a compressed context summary and mark older messages as compressed."""
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                "UPDATE sessions SET context_summary = ?, updated_at = ? WHERE id = ?",
                (summary, now, session_id),
            )
            await self.conn.execute(
                """
                UPDATE messages
                SET is_compressed = 1
                WHERE session_id = ? AND id <= ?
                """,
                (session_id, compressed_up_to_message_id),
            )
            await self.conn.commit()

    # --- Events ---

    async def insert_event(
        self, session_id: str, event_type: str, payload: dict[str, Any]
    ) -> StoredEvent:
        now = utc_now_iso()
        payload_json = json.dumps(payload, ensure_ascii=False)
        async with self._write_lock:
            cur = await self.conn.execute(
                """
                INSERT INTO events (session_id, type, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, event_type, payload_json, now),
            )
            event_id = int(cur.lastrowid)
            await self.conn.commit()
        return StoredEvent(
            id=event_id,
            session_id=session_id,
            type=event_type,
            payload=payload,
            created_at=now,
        )

    async def list_events_after(self, session_id: str, last_event_id: int) -> list[StoredEvent]:
        async with self.conn.execute(
            "SELECT * FROM events WHERE session_id = ? AND id > ? ORDER BY id ASC",
            (session_id, last_event_id),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_event(r) for r in rows]

    async def get_latest_event_id(self, session_id: str) -> int:
        async with self.conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS max_id FROM events WHERE session_id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        return int(row["max_id"]) if row else 0

    # --- Approvals ---

    async def create_approval(
        self,
        session_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        preview: dict[str, Any],
        transition_to_waiting: bool = False,
    ) -> ApprovalRecord:
        approval_id = str(uuid.uuid4())
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO tool_approvals
                    (id, session_id, tool_call_id, tool_name, arguments_json, preview_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    session_id,
                    tool_call_id,
                    tool_name,
                    json.dumps(arguments, ensure_ascii=False),
                    json.dumps(preview, ensure_ascii=False),
                    ApprovalStatus.PENDING.value,
                    now,
                ),
            )
            if transition_to_waiting:
                await self.conn.execute(
                    """
                    UPDATE sessions
                    SET state = ?, error_message = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (SessionState.WAITING_TOOL_APPROVAL.value, now, session_id),
                )
            await self.conn.commit()
        return ApprovalRecord(
            id=approval_id,
            session_id=session_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            arguments=arguments,
            preview=preview,
            status=ApprovalStatus.PENDING,
            rejection_reason=None,
            checkpoint_id=None,
            created_at=now,
            resolved_at=None,
        )

    async def get_approval(self, approval_id: str) -> ApprovalRecord | None:
        async with self.conn.execute(
            "SELECT * FROM tool_approvals WHERE id = ?", (approval_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_approval(row) if row else None

    async def get_pending_approval(self, session_id: str) -> ApprovalRecord | None:
        async with self.conn.execute(
            """
            SELECT * FROM tool_approvals
            WHERE session_id = ? AND status = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (session_id, ApprovalStatus.PENDING.value),
        ) as cur:
            row = await cur.fetchone()
        return _row_to_approval(row) if row else None

    async def list_approvals(
        self, session_id: str, status: ApprovalStatus | None = None
    ) -> list[ApprovalRecord]:
        if status is not None:
            query = "SELECT * FROM tool_approvals WHERE session_id = ? AND status = ? ORDER BY created_at DESC"
            params: tuple[Any, ...] = (session_id, status.value)
        else:
            query = "SELECT * FROM tool_approvals WHERE session_id = ? ORDER BY created_at DESC"
            params = (session_id,)
        async with self.conn.execute(query, params) as cur:
            rows = await cur.fetchall()
        return [_row_to_approval(r) for r in rows]

    async def resolve_approval(
        self,
        approval_id: str,
        status: ApprovalStatus,
        rejection_reason: str | None = None,
        checkpoint_id: str | None = None,
    ) -> ApprovalRecord | None:
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                """
                UPDATE tool_approvals
                SET status = ?, rejection_reason = ?, checkpoint_id = COALESCE(?, checkpoint_id), resolved_at = ?
                WHERE id = ?
                """,
                (status.value, rejection_reason, checkpoint_id, now, approval_id),
            )
            await self.conn.commit()
        return await self.get_approval(approval_id)

    async def set_approval_checkpoint(self, approval_id: str, checkpoint_id: str) -> None:
        async with self._write_lock:
            await self.conn.execute(
                "UPDATE tool_approvals SET checkpoint_id = ? WHERE id = ?",
                (checkpoint_id, approval_id),
            )
            await self.conn.commit()

    async def cancel_pending_approvals(self, session_id: str) -> list[str]:
        now = utc_now_iso()
        async with self._write_lock:
            async with self.conn.execute(
                "SELECT id FROM tool_approvals WHERE session_id = ? AND status = ?",
                (session_id, ApprovalStatus.PENDING.value),
            ) as cur:
                rows = await cur.fetchall()
            ids = [str(r["id"]) for r in rows]
            if ids:
                await self.conn.execute(
                    """
                    UPDATE tool_approvals
                    SET status = ?, resolved_at = ?
                    WHERE session_id = ? AND status = ?
                    """,
                    (
                        ApprovalStatus.CANCELLED.value,
                        now,
                        session_id,
                        ApprovalStatus.PENDING.value,
                    ),
                )
                await self.conn.commit()
        return ids

    # --- Checkpoints ---

    async def create_checkpoint(
        self,
        session_id: str,
        git_ref: str,
        commit_sha: str,
        tree_sha: str,
        reason: str,
        approval_id: str | None = None,
        checkpoint_id: str | None = None,
    ) -> CheckpointRecord:
        cid = checkpoint_id or str(uuid.uuid4())
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO checkpoints (id, session_id, approval_id, git_ref, commit_sha, tree_sha, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, session_id, approval_id, git_ref, commit_sha, tree_sha, reason, now),
            )
            await self.conn.commit()
        return CheckpointRecord(
            id=cid,
            session_id=session_id,
            approval_id=approval_id,
            git_ref=git_ref,
            commit_sha=commit_sha,
            tree_sha=tree_sha,
            reason=reason,
            created_at=now,
        )

    async def get_checkpoint(self, checkpoint_id: str) -> CheckpointRecord | None:
        async with self.conn.execute(
            "SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_checkpoint(row) if row else None

    async def list_checkpoints(self, session_id: str) -> list[CheckpointRecord]:
        async with self.conn.execute(
            "SELECT * FROM checkpoints WHERE session_id = ? ORDER BY created_at DESC",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_checkpoint(r) for r in rows]

    # --- Command logs ---

    async def create_command_log(
        self,
        session_id: str,
        command: str,
        workdir: str,
        approval_id: str | None = None,
        *,
        is_background: bool = False,
    ) -> CommandLogRecord:
        log_id = str(uuid.uuid4())
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                """
                INSERT INTO command_logs
                    (id, session_id, approval_id, command, workdir, status, exit_code, output, llm_output_tail, is_background, preview_urls_json, started_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL, '', '', ?, '[]', ?)
                """,
                (
                    log_id,
                    session_id,
                    approval_id,
                    command,
                    workdir,
                    CommandStatus.RUNNING.value,
                    1 if is_background else 0,
                    now,
                ),
            )
            await self.conn.commit()
        return CommandLogRecord(
            id=log_id,
            session_id=session_id,
            approval_id=approval_id,
            command=command,
            workdir=workdir,
            status=CommandStatus.RUNNING,
            exit_code=None,
            output="",
            llm_output_tail="",
            is_background=is_background,
            preview_urls=[],
            started_at=now,
            finished_at=None,
        )

    async def get_command_log(self, log_id: str) -> CommandLogRecord | None:
        async with self.conn.execute(
            "SELECT * FROM command_logs WHERE id = ?", (log_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_command_log(row) if row else None

    async def update_command_output(self, log_id: str, output: str) -> None:
        async with self._write_lock:
            await self.conn.execute(
                "UPDATE command_logs SET output = ? WHERE id = ?",
                (output, log_id),
            )
            await self.conn.commit()

    async def append_command_preview_urls(
        self, log_id: str, preview_urls: list[dict[str, Any]]
    ) -> None:
        async with self._write_lock:
            await self.conn.execute(
                "UPDATE command_logs SET preview_urls_json = ? WHERE id = ?",
                (json.dumps(preview_urls, ensure_ascii=False), log_id),
            )
            await self.conn.commit()

    async def update_command_log(
        self,
        log_id: str,
        status: CommandStatus,
        exit_code: int | None,
        output: str,
        llm_output_tail: str,
    ) -> CommandLogRecord | None:
        now = utc_now_iso()
        async with self._write_lock:
            await self.conn.execute(
                """
                UPDATE command_logs
                SET status = ?, exit_code = ?, output = ?, llm_output_tail = ?, finished_at = ?
                WHERE id = ?
                """,
                (status.value, exit_code, output, llm_output_tail, now, log_id),
            )
            await self.conn.commit()
        async with self.conn.execute(
            "SELECT * FROM command_logs WHERE id = ?", (log_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row_to_command_log(row) if row else None

    async def list_command_logs(self, session_id: str) -> list[CommandLogRecord]:
        async with self.conn.execute(
            "SELECT * FROM command_logs WHERE session_id = ? ORDER BY started_at DESC",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [_row_to_command_log(r) for r in rows]

    async def recover_interrupted_commands(self) -> int:
        """Mark RUNNING commands left behind after a server restart as CANCELLED."""
        now = utc_now_iso()
        async with self._write_lock:
            cur = await self.conn.execute(
                """
                UPDATE command_logs
                SET status = ?, finished_at = ?
                WHERE status = ?
                """,
                (CommandStatus.CANCELLED.value, now, CommandStatus.RUNNING.value),
            )
            await self.conn.commit()
            return int(cur.rowcount or 0)

    # --- Push subscriptions ---

    async def upsert_push_subscription(
        self,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: str = "",
    ) -> PushSubscriptionRecord:
        now = utc_now_iso()
        async with self._write_lock:
            async with self.conn.execute(
                "SELECT id, created_at FROM push_subscriptions WHERE endpoint = ?",
                (endpoint,),
            ) as cur:
                row = await cur.fetchone()
            if row is not None:
                sub_id = str(row["id"])
                created_at = str(row["created_at"])
                await self.conn.execute(
                    """
                    UPDATE push_subscriptions
                    SET p256dh = ?, auth = ?, user_agent = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (p256dh, auth, user_agent, now, sub_id),
                )
            else:
                sub_id = str(uuid.uuid4())
                created_at = now
                await self.conn.execute(
                    """
                    INSERT INTO push_subscriptions (id, endpoint, p256dh, auth, user_agent, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sub_id, endpoint, p256dh, auth, user_agent, created_at, now),
                )
            await self.conn.commit()
        return PushSubscriptionRecord(
            id=sub_id,
            endpoint=endpoint,
            p256dh=p256dh,
            auth=auth,
            user_agent=user_agent,
            created_at=created_at,
            updated_at=now,
        )

    async def delete_push_subscription(self, endpoint: str) -> bool:
        async with self._write_lock:
            cur = await self.conn.execute(
                "DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,)
            )
            await self.conn.commit()
            return (cur.rowcount or 0) > 0

    async def list_push_subscriptions(self) -> list[PushSubscriptionRecord]:
        async with self.conn.execute(
            "SELECT * FROM push_subscriptions ORDER BY updated_at DESC"
        ) as cur:
            rows = await cur.fetchall()
        return [
            PushSubscriptionRecord(
                id=r["id"],
                endpoint=r["endpoint"],
                p256dh=r["p256dh"],
                auth=r["auth"],
                user_agent=r["user_agent"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]
