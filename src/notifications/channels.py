"""Notification channel protocol and Web Panel DB implementation."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from sqlalchemy.orm import Session

from src.db.base import utcnow
from src.db.models import Notification


@runtime_checkable
class NotificationChannel(Protocol):
    """Protocol for outbound notification delivery channels."""

    channel_name: str

    def send(
        self,
        *,
        user_id: str,
        title: str,
        message: str,
        job_id: int | None = None,
    ) -> Any:
        """Deliver or enqueue a notification for the user."""
        ...


class WebNotificationChannel:
    """Persists notifications to the `notifications` table for the Web Panel."""

    channel_name: str = "web"

    def __init__(self, session: Session, *, commit: bool = True) -> None:
        self.session = session
        self.commit = commit

    def send(
        self,
        *,
        user_id: str,
        title: str,
        message: str,
        job_id: int | None = None,
    ) -> Notification:
        """Write a Notification row and return it."""
        row = Notification(
            user_id=user_id,
            job_id=job_id,
            channel=self.channel_name,
            title=title,
            message=message,
            is_sent=True,
            sent_at=utcnow(),
            is_read=False,
        )
        self.session.add(row)
        self.session.flush()
        if self.commit:
            self.session.commit()
        return row
