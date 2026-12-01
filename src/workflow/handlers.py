"""Extensible apply handler protocol and registry keyed by (source, apply_type)."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from src.core.models import ApplyResult
from src.db.models import Job


@runtime_checkable
class ApplyHandler(Protocol):
    """Protocol for source- and channel-specific application handlers."""

    source: str
    apply_type: str

    async def handle(
        self, job: Job, context: dict[str, Any] | None = None
    ) -> ApplyResult:
        """Execute or prepare the application action for the given job."""
        ...


class LinkedInEasyApplyHandler:
    """Stub handler for LinkedIn Easy Apply jobs (implemented in later phases)."""

    source: str = "linkedin"
    apply_type: str = "easy_apply"

    async def handle(
        self, job: Job, context: dict[str, Any] | None = None
    ) -> ApplyResult:
        """Return a safe dry-run stub result without submitting."""
        return ApplyResult(
            job_url=job.url,
            external_job_id=job.external_job_id,
            status="dry_run",
            dry_run=True,
            message="LinkedInEasyApplyHandler stub: ready for Phase 3/4 execution.",
        )


class ExternalNotifyHandler:
    """Stub handler for external-apply jobs that notify the user instead."""

    source: str = "linkedin"
    apply_type: str = "external"

    async def handle(
        self, job: Job, context: dict[str, Any] | None = None
    ) -> ApplyResult:
        """Return a skipped/notify stub result for external application links."""
        return ApplyResult(
            job_url=job.url,
            external_job_id=job.external_job_id,
            status="skipped",
            dry_run=True,
            message="ExternalNotifyHandler stub: external application requires manual apply.",
        )


class HandlerRegistry:
    """Registry mapping (source, apply_type) pairs to ApplyHandler instances."""

    def __init__(self, *, register_defaults: bool = True) -> None:
        self._handlers: dict[tuple[str, str], ApplyHandler] = {}
        if register_defaults:
            self.register(LinkedInEasyApplyHandler())
            self.register(ExternalNotifyHandler())

    def register(self, handler: ApplyHandler) -> None:
        """Register a handler for its (source, apply_type) key."""
        key = (handler.source.lower(), handler.apply_type.lower())
        self._handlers[key] = handler

    def resolve(self, source: str, apply_type: str) -> ApplyHandler:
        """Resolve a registered handler or raise KeyError if none matches."""
        key = (source.lower(), apply_type.lower())
        if key not in self._handlers:
            raise KeyError(
                f"No ApplyHandler registered for source={source!r}, apply_type={apply_type!r}"
            )
        return self._handlers[key]

    def has_handler(self, source: str, apply_type: str) -> bool:
        """Return True if a handler is registered for (source, apply_type)."""
        return (source.lower(), apply_type.lower()) in self._handlers


def create_default_registry() -> HandlerRegistry:
    """Create a HandlerRegistry populated with built-in handlers."""
    return HandlerRegistry(register_defaults=True)
