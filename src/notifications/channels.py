"""Notification channel protocol and Web / Telegram / Discord implementations."""

from __future__ import annotations

import logging
import os
from typing import Any, Protocol, runtime_checkable

import httpx
from sqlalchemy.orm import Session

from src.db.base import utcnow
from src.db.models import Notification

logger = logging.getLogger(__name__)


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


class TelegramNotificationChannel:
    """Outbound Telegram Bot API notification adapter."""

    channel_name: str = "telegram"

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 8.0,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self._transport = transport
        self.timeout = timeout

    def send(
        self,
        *,
        user_id: str,
        title: str,
        message: str,
        job_id: int | None = None,
    ) -> bool:
        if not self.bot_token or not self.chat_id:
            return False
        text = f"*{title}*\n{message}" if title else message
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                resp = client.post(
                    url,
                    json={"chat_id": self.chat_id, "text": text, "parse_mode": "Markdown"},
                )
                return resp.status_code < 400
        except httpx.HTTPError as exc:
            logger.warning("Telegram notification failed for %s: %s", user_id, exc)
            return False


class DiscordWebhookChannel:
    """Outbound Discord webhook notification adapter."""

    channel_name: str = "discord"

    def __init__(
        self,
        webhook_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 8.0,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self._transport = transport
        self.timeout = timeout

    def send(
        self,
        *,
        user_id: str,
        title: str,
        message: str,
        job_id: int | None = None,
    ) -> bool:
        if not self.webhook_url:
            return False
        content = f"**{title}**\n{message}" if title else message
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as client:
                resp = client.post(self.webhook_url, json={"content": content[:1900]})
                return resp.status_code < 400
        except httpx.HTTPError as exc:
            logger.warning("Discord notification failed for %s: %s", user_id, exc)
            return False


def build_notification_channels(session: Session) -> list[NotificationChannel]:
    """Build active notification channels from DB + optional environment variables."""
    channels: list[NotificationChannel] = [WebNotificationChannel(session)]
    tg_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    tg_chat = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if tg_token and tg_chat:
        channels.append(TelegramNotificationChannel(tg_token, tg_chat))
    discord_url = (os.getenv("DISCORD_WEBHOOK_URL") or "").strip()
    if discord_url:
        channels.append(DiscordWebhookChannel(discord_url))
    return channels
