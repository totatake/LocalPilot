"""Persistent sequential event bus with unified SSE frames, replay (Last-Event-ID), hooks, and delta batching."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from collections import defaultdict
from typing import Any, AsyncIterator, Awaitable, Callable

from app.db import Database
from app.models import StoredEvent

logger = logging.getLogger(__name__)

EventHook = Callable[[StoredEvent], Awaitable[None] | None]


def format_sse_event(event: StoredEvent) -> str:
    """Format a StoredEvent as a unified SSE frame without a hardcoded event: line."""
    data = json.dumps(
        {
            "id": event.id,
            "type": event.type,
            "payload": event.payload,
            "session_id": event.session_id,
            "created_at": event.created_at,
        },
        ensure_ascii=False,
    )
    return f"id: {event.id}\ndata: {data}\n\n"


class EventBus:
    """Persists events sequentially to SQLite, fans out SSE updates, and notifies hooks."""

    def __init__(self, db: Database, keepalive_sec: float = 15.0) -> None:
        self.db = db
        self.keepalive_sec = keepalive_sec
        self._subscribers: dict[str, set[asyncio.Queue[StoredEvent]]] = defaultdict(set)
        self._hooks: list[EventHook] = []

    def register_hook(self, hook: EventHook) -> None:
        """Register a post-publish hook (e.g. Phase 3 Web Push notifications)."""
        if hook not in self._hooks:
            self._hooks.append(hook)

    def unregister_hook(self, hook: EventHook) -> None:
        if hook in self._hooks:
            self._hooks.remove(hook)

    async def publish(
        self, session_id: str, event_type: str, payload: dict[str, Any]
    ) -> StoredEvent:
        event = await self.db.insert_event(session_id, event_type, payload)
        queues = list(self._subscribers.get(session_id, ()))
        for queue in queues:
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # Drop oldest live item; client can always recover via Last-Event-ID from SQLite
                try:
                    queue.get_nowait()
                    queue.put_nowait(event)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass

        for hook in list(self._hooks):
            try:
                result = hook(event)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("EventBus hook failed for event %s (%s)", event.id, event.type)

        return event

    async def subscribe(
        self, session_id: str, last_event_id: int = 0
    ) -> AsyncIterator[str]:
        """Yield SSE frames replaying missed events then streaming live events without gaps."""
        yield "retry: 2000\n\n"

        # Register live queue BEFORE reading DB so no event is missed in between
        queue: asyncio.Queue[StoredEvent] = asyncio.Queue(maxsize=500)
        self._subscribers[session_id].add(queue)
        sent_id = last_event_id

        try:
            missed = await self.db.list_events_after(session_id, last_event_id)
            for event in missed:
                if event.id > sent_id:
                    sent_id = event.id
                    yield format_sse_event(event)

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=self.keepalive_sec)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if event.id > sent_id:
                    sent_id = event.id
                    yield format_sse_event(event)
        finally:
            self._subscribers[session_id].discard(queue)
            if not self._subscribers[session_id]:
                self._subscribers.pop(session_id, None)


class DeltaBatcher:
    """Coalesces high-frequency text deltas before persisting/emitting SSE events."""

    def __init__(
        self,
        event_bus: EventBus,
        session_id: str,
        event_type: str,
        extra_payload: dict[str, Any] | None = None,
        flush_interval_sec: float = 0.15,
        flush_char_threshold: int = 120,
    ) -> None:
        self.event_bus = event_bus
        self.session_id = session_id
        self.event_type = event_type
        self.extra_payload = extra_payload or {}
        self.flush_interval_sec = flush_interval_sec
        self.flush_char_threshold = flush_char_threshold
        self._chunks: list[str] = []
        self._length = 0
        self._last_flush = time.monotonic()

    async def add(self, text: str) -> None:
        if not text:
            return
        self._chunks.append(text)
        self._length += len(text)
        now = time.monotonic()
        if (
            self._length >= self.flush_char_threshold
            or (now - self._last_flush) >= self.flush_interval_sec
        ):
            await self.flush()

    async def flush(self) -> None:
        if not self._chunks:
            return
        combined = "".join(self._chunks)
        self._chunks.clear()
        self._length = 0
        self._last_flush = time.monotonic()
        payload = {**self.extra_payload, "text": combined}
        await self.event_bus.publish(self.session_id, self.event_type, payload)
