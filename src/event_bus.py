"""Lightweight in-process async EventBus for Server-Sent Events (SSE)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class EventBus:
    """Non-blocking pub/sub event bus scoped per user (plus wildcard '*')."""

    def __init__(self, *, max_queue_size: int = 100) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: dict[str, set[asyncio.Queue[tuple[str, dict[str, Any]]]]] = {}

    def publish(
        self,
        event_type: str,
        data: dict[str, Any],
        *,
        user_id: str | None = None,
    ) -> int:
        """Publish an event without blocking callers; returns delivered subscriber count."""
        payload = {
            **data,
            "ts": data.get("ts") or _utc_iso(),
        }
        targets: list[asyncio.Queue[tuple[str, dict[str, Any]]]] = []
        if user_id:
            targets.extend(self._subscribers.get(user_id, ()))
            targets.extend(self._subscribers.get("*", ()))
        else:
            for qset in self._subscribers.values():
                targets.extend(qset)

        delivered = 0
        item = (event_type, payload)
        for q in targets:
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(item)
                delivered += 1
            except asyncio.QueueFull:
                pass
        return delivered

    async def subscribe(
        self,
        user_id: str = "*",
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Yield `(event_type, payload)` tuples until the consumer disconnects."""
        q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        bucket = self._subscribers.setdefault(user_id, set())
        bucket.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            bucket.discard(q)
            if not bucket:
                self._subscribers.pop(user_id, None)

    def clear(self) -> None:
        """Remove all subscribers (useful in tests)."""
        self._subscribers.clear()


_BUS = EventBus()


def get_event_bus() -> EventBus:
    """Return the process-wide EventBus singleton."""
    return _BUS
