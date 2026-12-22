"""Global serializer for the shared Playwright/Chrome browser session."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, TypeVar
from uuid import uuid4

from src.event_bus import EventBus, get_event_bus

T = TypeVar("T")


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class BrowserCoordinator:
    """Ensure only one Playwright task touches the shared Chrome profile at a time.

    Designed so scans, Easy Apply runs, LinkedIn CV syncs, company enrichment,
    and future bulk/auto-apply queues all share one visible FIFO lock & status feed.
    """

    def __init__(self, bus: EventBus | None = None) -> None:
        self._lock = asyncio.Lock()
        self._bus = bus
        self._active_task: dict[str, Any] | None = None
        self._queued_tasks: list[dict[str, Any]] = []

    def _event_bus(self) -> EventBus:
        return self._bus if self._bus is not None else get_event_bus()

    def get_status(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of active and queued browser work."""
        return {
            "busy": self._active_task is not None,
            "active": dict(self._active_task) if self._active_task is not None else None,
            "queued_count": len(self._queued_tasks),
            "queued": [dict(item) for item in self._queued_tasks],
        }

    def _publish_status(self, *, user_id: str | None = None) -> None:
        self._event_bus().publish("browser_status", self.get_status(), user_id=user_id)

    async def run_exclusive(
        self,
        task_type: str,
        label: str,
        coro_fn: Callable[[], Awaitable[T]],
        *,
        user_id: str = "default",
    ) -> T:
        """Queue and execute `coro_fn` with exclusive access to the browser session."""
        task_entry: dict[str, Any] = {
            "id": uuid4().hex[:8],
            "task_type": task_type,
            "label": label,
            "user_id": user_id,
            "queued_at": _utc_iso(),
        }
        self._queued_tasks.append(task_entry)
        self._publish_status()
        try:
            async with self._lock:
                self._queued_tasks = [
                    item for item in self._queued_tasks if item["id"] != task_entry["id"]
                ]
                self._active_task = {
                    **task_entry,
                    "started_at": _utc_iso(),
                }
                self._publish_status()
                try:
                    return await coro_fn()
                finally:
                    self._active_task = None
                    self._publish_status()
        except BaseException:
            self._queued_tasks = [
                item for item in self._queued_tasks if item["id"] != task_entry["id"]
            ]
            self._publish_status()
            raise


_COORDINATOR = BrowserCoordinator()


def get_browser_coordinator() -> BrowserCoordinator:
    """Return the process-wide BrowserCoordinator singleton."""
    return _COORDINATOR
