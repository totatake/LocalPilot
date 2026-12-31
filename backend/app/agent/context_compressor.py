"""Automatic and manual context compression to prevent local-LLM context overflow."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.config import Settings
from app.db import Database
from app.event_bus import EventBus
from app.llm_client import LLMClientProtocol
from app.models import CompressContextResponse, ContextStatsResponse, MessageRecord

logger = logging.getLogger(__name__)

_SUMMARY_SYSTEM_PROMPT = """You are a technical context compressor for a coding agent.
Summarize the conversation history and tool results below concisely so the coding agent can continue working seamlessly.

Preserve strictly:
- User goals, constraints, and feedback/rejections
- Key files inspected/modified and important line numbers or symbols
- Decisions made, errors encountered, and test/command outcomes
- What still needs to be done

Write concise bullet points in the same language as the user's messages (max ~400 words). Do NOT call any tools."""

_MAX_SNIPPET_CHARS = 1500
_MAX_FALLBACK_LINES = 18


def estimate_messages_chars(
    messages: list[MessageRecord],
    *,
    plan_markdown: str = "",
    context_summary: str = "",
) -> int:
    total = len(plan_markdown) + len(context_summary)
    for m in messages:
        if m.is_compressed:
            continue
        total += len(m.content)
        if m.tool_calls:
            total += len(json.dumps(m.tool_calls, ensure_ascii=False))
    return total


def find_safe_compression_cutoff(
    uncompressed: list[MessageRecord], keep_recent: int
) -> int:
    """Return how many leading uncompressed messages can be safely compressed.

    Guarantees we NEVER split between an assistant(tool_calls) message and its role='tool' results.
    """
    n = len(uncompressed)
    if n <= keep_recent or keep_recent < 1:
        return 0

    cut = n - keep_recent

    def _is_safe(idx: int) -> bool:
        if idx <= 0 or idx >= n:
            return False
        # The first kept message must NOT be a tool result orphaned from its assistant call
        if uncompressed[idx].role == "tool":
            return False
        # The last compressed message must NOT be an assistant with tool_calls whose results live at idx+
        prev = uncompressed[idx - 1]
        if prev.role == "assistant" and prev.tool_calls:
            return False
        return True

    # Prefer walking backward to keep more recent context intact
    candidate = cut
    while candidate > 0 and not _is_safe(candidate):
        candidate -= 1
    if candidate > 0:
        return candidate

    # Fallback: walk forward keeping at least 1 recent message
    candidate = cut + 1
    while candidate < n and not _is_safe(candidate):
        candidate += 1
    return candidate if candidate < n else 0


def _format_messages_for_summary(messages: list[MessageRecord]) -> str:
    lines: list[str] = []
    for m in messages:
        label = m.role.upper()
        if m.role == "tool" and m.tool_name:
            label = f"TOOL({m.tool_name})"
        body = (m.content or "").strip()
        if len(body) > _MAX_SNIPPET_CHARS:
            body = body[:_MAX_SNIPPET_CHARS] + "\n...[truncated]..."
        if m.role == "assistant" and m.tool_calls:
            called = ", ".join(
                str((tc.get("function") or {}).get("name", ""))
                for tc in m.tool_calls
            )
            prefix = f"[tool_calls: {called}] " if called else ""
            body = prefix + body
        if body:
            lines.append(f"[{label}] {body}")
    return "\n\n".join(lines)


def _fallback_extractive_summary(
    existing_summary: str, to_compress: list[MessageRecord]
) -> str:
    bullets: list[str] = []
    if existing_summary.strip():
        bullets.append(existing_summary.strip()[:1200])
    for m in to_compress:
        snippet = (m.content or "").strip().replace("\n", " ")
        if not snippet and m.tool_calls:
            names = ", ".join(
                str((tc.get("function") or {}).get("name", "")) for tc in m.tool_calls
            )
            snippet = f"Called tools: {names}"
        if not snippet:
            continue
        tag = f"tool:{m.tool_name}" if m.role == "tool" and m.tool_name else m.role
        bullets.append(f"- ({tag}) {snippet[:180]}")
        if len(bullets) >= _MAX_FALLBACK_LINES:
            break
    return "\n".join(bullets) or "(Earlier messages compressed)"


class ContextCompressor:
    """Monitors per-session context size and compresses older turns into context_summary."""

    def __init__(
        self,
        db: Database,
        event_bus: EventBus,
        settings: Settings,
        llm_client: LLMClientProtocol,
    ) -> None:
        self.db = db
        self.event_bus = event_bus
        self.settings = settings
        self.llm_client = llm_client

    async def get_stats(self, session_id: str) -> ContextStatsResponse:
        session = await self.db.get_session(session_id)
        if session is None:
            raise LookupError(f"Session not found: {session_id}")

        uncompressed = [m for m in session.messages if not m.is_compressed]
        compressed_count = len(session.messages) - len(uncompressed)
        estimated = estimate_messages_chars(
            session.messages,
            plan_markdown=session.plan_markdown,
            context_summary=session.context_summary,
        )
        return ContextStatsResponse(
            session_id=session.id,
            total_messages=len(session.messages),
            uncompressed_messages=len(uncompressed),
            compressed_messages=compressed_count,
            estimated_chars=estimated,
            threshold_chars=self.settings.effective_compress_char_threshold,
            has_summary=bool(session.context_summary.strip()),
            context_summary=session.context_summary,
            compress_enabled=self.settings.context_compress_enabled,
        )

    async def compress(
        self,
        session_id: str,
        *,
        model_name: str | None = None,
        force: bool = False,
    ) -> CompressContextResponse:
        session = await self.db.get_session(session_id)
        if session is None:
            raise LookupError(f"Session not found: {session_id}")

        uncompressed = [m for m in session.messages if not m.is_compressed]
        before_chars = estimate_messages_chars(
            session.messages,
            plan_markdown=session.plan_markdown,
            context_summary=session.context_summary,
        )

        if not force:
            if not self.settings.context_compress_enabled:
                return CompressContextResponse(
                    compressed=False,
                    compressed_count=0,
                    kept_count=len(uncompressed),
                    before_chars=before_chars,
                    after_chars=before_chars,
                    summary=session.context_summary,
                )
            if (
                len(uncompressed) < self.settings.context_compress_min_messages
                or before_chars < self.settings.effective_compress_char_threshold
            ):
                return CompressContextResponse(
                    compressed=False,
                    compressed_count=0,
                    kept_count=len(uncompressed),
                    before_chars=before_chars,
                    after_chars=before_chars,
                    summary=session.context_summary,
                )

        keep_recent = max(1, self.settings.context_compress_keep_recent)
        if force and len(uncompressed) <= keep_recent:
            keep_recent = min(2, max(1, len(uncompressed) - 1))

        cut = find_safe_compression_cutoff(uncompressed, keep_recent)
        if cut <= 0:
            return CompressContextResponse(
                compressed=False,
                compressed_count=0,
                kept_count=len(uncompressed),
                before_chars=before_chars,
                after_chars=before_chars,
                summary=session.context_summary,
            )

        to_compress = uncompressed[:cut]
        kept = uncompressed[cut:]
        transcript = _format_messages_for_summary(to_compress)
        existing_block = (
            f"Existing summary:\n{session.context_summary.strip()}\n\n"
            if session.context_summary.strip()
            else ""
        )
        summary_messages: list[dict[str, Any]] = [
            {"role": "system", "content": _SUMMARY_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"{existing_block}"
                    f"New older messages to fold into the summary:\n\n{transcript}"
                ),
            },
        ]

        effective_model = (
            (model_name or "").strip()
            or session.model_name.strip()
            or self.settings.llm_model
        )

        new_summary = ""
        try:
            resp = await self.llm_client.complete(
                summary_messages,
                tools=[],
                model=effective_model,
            )
            new_summary = (resp.content or "").strip()
        except Exception as exc:
            logger.warning(
                "LLM context compression failed for session %s (%s); using extractive fallback",
                session_id,
                exc,
            )

        if not new_summary:
            new_summary = _fallback_extractive_summary(session.context_summary, to_compress)

        await self.db.update_session_context_summary(
            session_id,
            new_summary,
            compressed_up_to_message_id=to_compress[-1].id,
        )

        after_chars = estimate_messages_chars(
            kept,
            plan_markdown=session.plan_markdown,
            context_summary=new_summary,
        )
        await self.event_bus.publish(
            session_id,
            "context_compressed",
            {
                "compressed_count": len(to_compress),
                "kept_count": len(kept),
                "before_chars": before_chars,
                "after_chars": after_chars,
                "summary": new_summary,
            },
        )
        return CompressContextResponse(
            compressed=True,
            compressed_count=len(to_compress),
            kept_count=len(kept),
            before_chars=before_chars,
            after_chars=after_chars,
            summary=new_summary,
        )
