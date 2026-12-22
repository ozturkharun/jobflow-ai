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

    def open_queue(
        self,
        user_id: str = "*",
    ) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        """Register and return a raw subscriber queue for timeout-safe SSE loops."""
        q: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._subscribers.setdefault(user_id, set()).add(q)
        return q

    def close_queue(
        self,
        q: asyncio.Queue[tuple[str, dict[str, Any]]],
        user_id: str = "*",
    ) -> None:
        """Unregister a queue previously obtained from `open_queue`."""
        bucket = self._subscribers.get(user_id)
        if bucket is not None:
            bucket.discard(q)
            if not bucket:
                self._subscribers.pop(user_id, None)

    async def subscribe(
        self,
        user_id: str = "*",
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Yield `(event_type, payload)` tuples until the consumer disconnects."""
        q = self.open_queue(user_id)
        try:
            while True:
                yield await q.get()
        finally:
            self.close_queue(q, user_id)

    def clear(self) -> None:
        """Remove all subscribers (useful in tests)."""
        self._subscribers.clear()


_BUS = EventBus()


def get_event_bus() -> EventBus:
    """Return the process-wide EventBus singleton."""
    return _BUS
