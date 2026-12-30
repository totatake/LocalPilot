"""Persistent sequential event bus with SSE replay (Last-Event-ID) and delta batching."""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from typing import Any, AsyncIterator

from app.db import Database
from app.models import StoredEvent


def format_sse_event(event: StoredEvent) -> str:
    """Format a StoredEvent as an SSE frame."""
    data = json.dumps(
        {
            "id": event.id,
            "session_id": event.session_id,
            "event_type": event.event_type,
            "payload": event.payload,
            "created_at": event.created_at,
        },
        ensure_ascii=False,
    )
    return f"id: {event.id}\nevent: {event.event_type}\ndata: {data}\n\n"


class EventBus:
    """Persists events sequentially to SQLite and fans out live updates to SSE subscribers."""

    def __init__(self, db: Database, keepalive_sec: float = 15.0) -> None:
        self.db = db
        self.keepalive_sec = keepalive_sec
        self._subscribers: dict[str, set[asyncio.Queue[StoredEvent]]] = defaultdict(set)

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
