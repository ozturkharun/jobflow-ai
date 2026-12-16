"""Strict job workflow state machine with persistent audit transitions."""

from __future__ import annotations

from enum import Enum

from sqlalchemy.orm import Session

from src.db.models import Job, StateTransition


class JobStatus(str, Enum):
    """Lifecycle states for a discovered job posting."""

    DISCOVERED = "DISCOVERED"
    PRE_FILTERED_OUT = "PRE_FILTERED_OUT"
    EVALUATED_REJECTED = "EVALUATED_REJECTED"
    NEEDS_EXTERNAL_APPLY = "NEEDS_EXTERNAL_APPLY"
    NOTIFIED = "NOTIFIED"
    PREPARING_FORM = "PREPARING_FORM"
    NEEDS_HUMAN_INPUT = "NEEDS_HUMAN_INPUT"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    SKIPPED_BY_USER = "SKIPPED_BY_USER"
    APPLYING = "APPLYING"
    APPLIED = "APPLIED"
    ALREADY_APPLIED = "ALREADY_APPLIED"
    FAILED = "FAILED"


ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.DISCOVERED: frozenset(
        {
            JobStatus.PRE_FILTERED_OUT,
            JobStatus.EVALUATED_REJECTED,
            JobStatus.NEEDS_EXTERNAL_APPLY,
            JobStatus.PREPARING_FORM,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.ALREADY_APPLIED,
            JobStatus.FAILED,
        }
    ),
    JobStatus.PRE_FILTERED_OUT: frozenset(
        {
            JobStatus.APPLYING,
            JobStatus.SKIPPED_BY_USER,
        }
    ),
    JobStatus.EVALUATED_REJECTED: frozenset(
        {
            JobStatus.APPLYING,
            JobStatus.AWAITING_APPROVAL,
            JobStatus.SKIPPED_BY_USER,
        }
    ),
    JobStatus.NEEDS_EXTERNAL_APPLY: frozenset(
        {
            JobStatus.NOTIFIED,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.FAILED,
        }
    ),
    JobStatus.NOTIFIED: frozenset(
        {
            JobStatus.APPLIED,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.FAILED,
        }
    ),
    JobStatus.PREPARING_FORM: frozenset(
        {
            JobStatus.NEEDS_HUMAN_INPUT,
            JobStatus.AWAITING_APPROVAL,
            JobStatus.APPLYING,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.ALREADY_APPLIED,
            JobStatus.FAILED,
        }
    ),
    JobStatus.NEEDS_HUMAN_INPUT: frozenset(
        {
            JobStatus.PREPARING_FORM,
            JobStatus.AWAITING_APPROVAL,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.FAILED,
        }
    ),
    JobStatus.AWAITING_APPROVAL: frozenset(
        {
            JobStatus.APPLYING,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.ALREADY_APPLIED,
            JobStatus.FAILED,
        }
    ),
    JobStatus.SKIPPED_BY_USER: frozenset(),
    JobStatus.APPLYING: frozenset(
        {
            JobStatus.APPLIED,
            JobStatus.NEEDS_HUMAN_INPUT,
            JobStatus.FAILED,
        }
    ),
    JobStatus.APPLIED: frozenset(),
    JobStatus.ALREADY_APPLIED: frozenset(),
    JobStatus.FAILED: frozenset(
        {
            JobStatus.PREPARING_FORM,
            JobStatus.NEEDS_EXTERNAL_APPLY,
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
        job.application_source = "applied_by_app"
    elif status_val == JobStatus.ALREADY_APPLIED.value:
        job.application_source = "already_applied_external"
    else:
        job.application_source = "not_applied"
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
