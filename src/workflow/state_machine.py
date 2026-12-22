"""Strict job workflow state machine with persistent audit transitions."""

from __future__ import annotations

from enum import Enum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import Job, StateTransition


class JobStatus(str, Enum):
    """Application workflow lifecycle states for a discovered job posting."""

    DISCOVERED = "DISCOVERED"
    OPEN = "OPEN"
    NEEDS_HUMAN_INPUT = "NEEDS_HUMAN_INPUT"
    APPLYING = "APPLYING"
    READY_TO_SUBMIT = "READY_TO_SUBMIT"
    APPLIED = "APPLIED"
    SKIPPED_BY_USER = "SKIPPED_BY_USER"
    FAILED = "FAILED"


class EnrichmentStatus(str, Enum):
    """Company LinkedIn enrichment lifecycle states."""

    IDLE = "idle"
    PENDING = "pending"
    ENRICHING = "enriching"
    COMPLETED = "completed"
    FAILED = "failed"


class ScanRunStatus(str, Enum):
    """Background scan run lifecycle states."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ApplicationStatus(str, Enum):
    """Application record lifecycle states."""

    DRY_RUN = "dry_run"
    READY_TO_SUBMIT = "ready_to_submit"
    SUBMITTED = "submitted"
    NEEDS_INPUT = "needs_input"
    REVERTED = "reverted"
    FAILED = "failed"


class ApplicationSource(str, Enum):
    """Origin of a job's application state."""

    NOT_APPLIED = "not_applied"
    APPLIED_BY_APP = "applied_by_app"
    APPLIED_BY_USER = "applied_by_user"
    ALREADY_APPLIED_EXTERNAL = "already_applied_external"


ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.DISCOVERED: frozenset(
        {
            JobStatus.OPEN,
            JobStatus.NEEDS_HUMAN_INPUT,
            JobStatus.APPLYING,
            JobStatus.APPLIED,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.FAILED,
        }
    ),
    JobStatus.OPEN: frozenset(
        {
            JobStatus.NEEDS_HUMAN_INPUT,
            JobStatus.APPLYING,
            JobStatus.APPLIED,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.FAILED,
        }
    ),
    JobStatus.NEEDS_HUMAN_INPUT: frozenset(
        {
            JobStatus.OPEN,
            JobStatus.APPLYING,
            JobStatus.APPLIED,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.FAILED,
        }
    ),
    JobStatus.APPLYING: frozenset(
        {
            JobStatus.APPLIED,
            JobStatus.READY_TO_SUBMIT,
            JobStatus.NEEDS_HUMAN_INPUT,
            JobStatus.OPEN,
            JobStatus.FAILED,
        }
    ),
    JobStatus.READY_TO_SUBMIT: frozenset(
        {
            JobStatus.APPLIED,
            JobStatus.OPEN,
            JobStatus.FAILED,
        }
    ),
    JobStatus.APPLIED: frozenset({JobStatus.OPEN}),
    JobStatus.SKIPPED_BY_USER: frozenset({JobStatus.OPEN}),
    JobStatus.FAILED: frozenset(
        {
            JobStatus.OPEN,
            JobStatus.APPLYING,
            JobStatus.SKIPPED_BY_USER,
        }
    ),
}


class InvalidTransitionError(ValueError):
    """Raised when a job status transition violates ALLOWED_TRANSITIONS."""


def sync_application_source(job: Job) -> str:
    """Enforce Single Source of Truth between `job.status` and `job.application_source`."""
    status_val = str(job.status or "")
    if status_val == JobStatus.APPLIED.value:
        if job.application_source not in {
            ApplicationSource.ALREADY_APPLIED_EXTERNAL.value,
            ApplicationSource.APPLIED_BY_USER.value,
        }:
            job.application_source = ApplicationSource.APPLIED_BY_APP.value
    else:
        job.application_source = ApplicationSource.NOT_APPLIED.value
    return job.application_source


def transition_job_status(
    session: Session,
    job: Job,
    to_status: JobStatus | str,
    *,
    reason: str = "",
    actor: str = "system",
    commit: bool = False,
) -> StateTransition:
    """Validate and apply a job status transition, recording a StateTransition row."""
    from_status = JobStatus(job.status)
    target = JobStatus(to_status)

    allowed = ALLOWED_TRANSITIONS.get(from_status, frozenset())
    if target not in allowed:
        raise InvalidTransitionError(
            f"Invalid job status transition: {from_status.value} -> {target.value}"
        )

    job.status = target.value
    sync_application_source(job)
    transition = StateTransition(
        user_id=job.user_id,
        job_id=job.id,
        from_status=from_status.value,
        to_status=target.value,
        reason=reason,
        actor=actor,
    )
    session.add(transition)
    session.flush()
    if commit:
        session.commit()
    return transition


def recover_stale_applying_jobs(
    session: Session,
    *,
    actor: str = "system_startup",
    commit: bool = False,
) -> list[int]:
    """Recover jobs left stuck in APPLYING (or READY_TO_SUBMIT) after a crash/restart."""
    reason = "Recovered stale APPLYING state after server restart"
    stale_jobs = session.scalars(
        select(Job).where(Job.status == JobStatus.APPLYING.value)
    ).all()
    recovered_ids: list[int] = []
    for job in stale_jobs:
        meta = dict(job.metadata_json or {}) if isinstance(job.metadata_json, dict) else {}
        meta["last_error"] = reason
        job.metadata_json = meta
        transition_job_status(
            session,
            job,
            JobStatus.FAILED,
            reason=reason,
            actor=actor,
            commit=False,
        )
        recovered_ids.append(job.id)

    stale_ready = session.scalars(
        select(Job).where(Job.status == JobStatus.READY_TO_SUBMIT.value)
    ).all()
    for job in stale_ready:
        transition_job_status(
            session,
            job,
            JobStatus.OPEN,
            reason="Recovered stale READY_TO_SUBMIT state after server restart",
            actor=actor,
            commit=False,
        )
        recovered_ids.append(job.id)

    if recovered_ids and commit:
        session.commit()
    return recovered_ids


def can_auto_apply(job: Job, company: Any | None = None) -> tuple[bool, str]:
    """Guard check before an automated or bulk application starts for a job."""
    if str(job.status or "") != JobStatus.OPEN.value:
        return False, f"Job status must be OPEN (got {job.status})."
    if getattr(job, "match_score", None) is None:
        return False, "Job has not been scored by AI yet."
    if str(getattr(job, "apply_type", "") or "") != "easy_apply":
        return False, "Only Easy Apply jobs support automated application."
    if company is not None and str(getattr(company, "list_status", "") or "") == "blacklist":
        return False, "Company is blacklisted."
    return True, ""
