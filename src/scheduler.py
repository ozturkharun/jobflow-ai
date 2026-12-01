"""APScheduler wrapper with active-hours and daily apply limit guards."""

from __future__ import annotations

from datetime import datetime, time, timezone
from typing import Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.config import AppSettings, get_settings
from src.db.models import Application


def _parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    return time(hour=int(parts[0]), minute=int(parts[1]))


def is_within_active_hours(
    start_hhmm: str, end_hhmm: str, now: datetime | None = None
) -> bool:
    """Return True if `now` falls within [start_hhmm, end_hhmm]."""
    current = (now or datetime.now()).time()
    start = _parse_hhmm(start_hhmm)
    end = _parse_hhmm(end_hhmm)
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end


def can_auto_apply_today(
    session: Session, user_id: str, daily_limit: int
) -> bool:
    """Return True if `user_id` is below `daily_limit` applications for today (UTC)."""
    today_start = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    count = session.scalar(
        select(func.count(Application.id)).where(
            Application.user_id == user_id,
            Application.status.in_(("submitted", "dry_run")),
            Application.created_at >= today_start,
        )
    )
    return int(count or 0) < daily_limit


class ScanScheduler:
    """Periodic scan scheduler enforcing active hours and daily limits."""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self.settings = settings or get_settings()
        self.scheduler = AsyncIOScheduler()

    def add_interval_scan(
        self,
        callback: Callable[[], Awaitable[None]],
        *,
        minutes: int = 30,
        job_id: str = "periodic_scan",
    ) -> None:
        """Schedule an async scan callback gated by active hours."""

        async def _guarded() -> None:
            if not is_within_active_hours(
                self.settings.active_hours_start,
                self.settings.active_hours_end,
            ):
                return
            await callback()

        self.scheduler.add_job(
            _guarded,
            trigger="interval",
            minutes=minutes,
            id=job_id,
            replace_existing=True,
        )

    def start(self) -> None:
        """Start the underlying AsyncIOScheduler if not already running."""
        if not self.scheduler.running:
            self.scheduler.start()

    def shutdown(self) -> None:
        """Shut down the scheduler safely if running."""
        if self.scheduler.running:
            try:
                self.scheduler.shutdown(wait=False)
            except Exception:
                pass
