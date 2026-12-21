"""Strict job workflow state machine with persistent audit transitions."""

from __future__ import annotations

from enum import Enum

from sqlalchemy.orm import Session

from src.db.models import Job, StateTransition


class JobStatus(str, Enum):
    """Application workflow lifecycle states for a discovered job posting."""

    DISCOVERED = "DISCOVERED"
    OPEN = "OPEN"
    NEEDS_HUMAN_INPUT = "NEEDS_HUMAN_INPUT"
    APPLYING = "APPLYING"
    APPLIED = "APPLIED"
    SKIPPED_BY_USER = "SKIPPED_BY_USER"
    FAILED = "FAILED"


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
            JobStatus.NEEDS_HUMAN_INPUT,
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
