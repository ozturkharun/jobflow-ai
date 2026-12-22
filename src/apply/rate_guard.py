"""Daily submission rate guard and CAPTCHA cooldown tracker."""

from __future__ import annotations

from datetime import datetime, timezone
import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.db.models import Application


def count_todays_applied_jobs(session: Session, user_id: str) -> int:
    """Count real submitted applications recorded today (UTC) for `user_id`."""
    now = datetime.now(timezone.utc)
    start_of_day = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    count = session.scalar(
        select(func.count(Application.id)).where(
            Application.user_id == user_id,
            Application.status == "submitted",
            Application.dry_run.is_(False),
            Application.submitted_at >= start_of_day,
        )
    )
    return int(count or 0)


def check_daily_apply_limit(
    session: Session,
    user_id: str,
    limit: int,
) -> tuple[bool, int, int]:
    """Return `(allowed, used_today, limit)` for real submitted applications."""
    used = count_todays_applied_jobs(session, user_id)
    effective_limit = max(0, int(limit))
    if effective_limit == 0:
        return True, used, effective_limit
    return used < effective_limit, used, effective_limit


class CaptchaCooldown:
    """In-memory per-user cooldown to pause LinkedIn scans after a CAPTCHA/checkpoint."""

    def __init__(self) -> None:
        self._until: dict[str, float] = {}

    def record_captcha(self, user_id: str, *, minutes: int = 30) -> None:
        self._until[user_id] = time.monotonic() + max(1, minutes) * 60

    def is_in_cooldown(self, user_id: str) -> tuple[bool, int]:
        deadline = self._until.get(user_id)
        if deadline is None:
            return False, 0
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            self._until.pop(user_id, None)
            return False, 0
        return True, remaining

    def clear(self, user_id: str) -> None:
        self._until.pop(user_id, None)


_COOLDOWN = CaptchaCooldown()


def get_captcha_cooldown() -> CaptchaCooldown:
    """Return the process-wide CaptchaCooldown singleton."""
    return _COOLDOWN
