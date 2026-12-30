"""Plan management tool: update_plan."""

from __future__ import annotations

from pathlib import Path

from app.db import Database
from app.event_bus import EventBus


async def update_plan(
    db: Database,
    event_bus: EventBus,
    data_dir: Path,
    session_id: str,
    content: str,
) -> str:
    """Persist implementation_plan.md in SQLite and mirror to backend data directory."""
    if not isinstance(content, str) or not content.strip():
        return "Error: 'content' must be a non-empty Markdown string."

    version, updated_at = await db.update_session_plan(session_id, content)

    mirror_dir = data_dir / "sessions" / session_id
    mirror_dir.mkdir(parents=True, exist_ok=True)
    mirror_file = mirror_dir / "implementation_plan.md"
    mirror_file.write_text(content, encoding="utf-8")

    await event_bus.publish(
        session_id,
        "plan_updated",
        {
            "plan_markdown": content,
            "plan_version": version,
            "updated_at": updated_at,
        },
    )
    return f"Updated implementation_plan.md (version {version}, {len(content.splitlines())} lines)."
