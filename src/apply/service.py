"""Unified Assisted Apply service shared by Web Panel, CLI, and Orchestrator."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.apply.rate_guard import check_daily_apply_limit
from src.db.base import utcnow
from src.db.models import Application, Job
from src.workflow.state_machine import (
    ApplicationSource,
    ApplicationStatus,
    JobStatus,
    transition_job_status,
)


class DailyApplyLimitExceededError(ValueError):
    """Raised when live Assisted Apply exceeds the configured daily limit."""

    def __init__(self, used: int, limit: int) -> None:
        self.used = used
        self.limit = limit
        super().__init__(f"Daily apply limit reached ({used}/{limit}).")


def prepare_or_submit_application(
    session: Session,
    job: Job,
    user_id: str,
    *,
    resume_source: str = "linkedin_default",
    linkedin_resume_name: str | None = None,
    resume_version_id: int | None = None,
    dry_run: bool = True,
    daily_apply_limit: int | None = None,
    actor: str = "user",
) -> dict[str, Any]:
    """Prepare an Assisted Apply action with idempotency and honest DRY_RUN handling.

    - If already APPLIED, returns an idempotent no-op response (no duplicate Application row).
    - If `dry_run=True`, logs a `dry_run` preview record and leaves the job in `OPEN`
      (never falsely marks it as `APPLIED` or `READY_TO_SUBMIT`).
    - If `dry_run=False`, transitions to `READY_TO_SUBMIT` for user review & submit.
    """
    if job.status == JobStatus.APPLIED.value:
        return {
            "job_id": job.id,
            "status": job.status,
            "application_source": job.application_source,
            "dry_run": dry_run,
            "idempotent": True,
            "needs_user_submit": False,
        }

    chosen_rv_id = resume_version_id if resume_source == "app_cv" else None
    app_row = session.scalars(
        select(Application)
        .where(Application.job_id == job.id)
        .order_by(Application.id.desc())
    ).first()

    snap = (
        dict(app_row.form_snapshot or {})
        if app_row is not None and isinstance(app_row.form_snapshot, dict)
        else {}
    )
    snap["resume_source"] = resume_source
    snap["linkedin_resume_name"] = linkedin_resume_name

    if dry_run:
        now = utcnow()
        if app_row is None:
            app_row = Application(
                user_id=user_id,
                job_id=job.id,
                resume_version_id=chosen_rv_id,
                apply_channel=f"{job.source}_{job.apply_type}",
                status=ApplicationStatus.DRY_RUN.value,
                dry_run=True,
                form_snapshot=snap,
                submitted_at=now,
            )
            session.add(app_row)
        else:
            app_row.resume_version_id = chosen_rv_id
            app_row.form_snapshot = snap
            app_row.status = ApplicationStatus.DRY_RUN.value
            app_row.dry_run = True
            app_row.submitted_at = now
        meta = dict(job.metadata_json or {}) if isinstance(job.metadata_json, dict) else {}
        meta["last_dry_run_at"] = now.isoformat()
        job.metadata_json = meta
        if job.status != JobStatus.OPEN.value:
            transition_job_status(
                session,
                job,
                JobStatus.OPEN,
                reason="Dry-run preview completed (not submitted)",
                actor=actor,
            )
        session.commit()
        return {
            "job_id": job.id,
            "status": job.status,
            "application_source": job.application_source,
            "resume_source": resume_source,
            "linkedin_resume_name": linkedin_resume_name,
            "resume_version_id": app_row.resume_version_id,
            "dry_run": True,
            "needs_user_submit": False,
        }

    # Live Assisted Apply: enforce daily limit, stop at READY_TO_SUBMIT for user's Submit click
    if daily_apply_limit is not None and daily_apply_limit > 0:
        allowed, used, lim = check_daily_apply_limit(session, user_id, daily_apply_limit)
        if not allowed:
            raise DailyApplyLimitExceededError(used, lim)
    if job.status != JobStatus.APPLYING.value:
        transition_job_status(
            session, job, JobStatus.APPLYING, reason="Assisted Apply started", actor=actor
        )
    if app_row is None:
        app_row = Application(
            user_id=user_id,
            job_id=job.id,
            resume_version_id=chosen_rv_id,
            apply_channel=f"{job.source}_{job.apply_type}",
            status=ApplicationStatus.READY_TO_SUBMIT.value,
            dry_run=False,
            form_snapshot=snap,
        )
        session.add(app_row)
    else:
        app_row.resume_version_id = chosen_rv_id
        app_row.form_snapshot = snap
        app_row.status = ApplicationStatus.READY_TO_SUBMIT.value
        app_row.dry_run = False
    transition_job_status(
        session,
        job,
        JobStatus.READY_TO_SUBMIT,
        reason="Prepared for user review and submit",
        actor=actor,
        commit=True,
    )
    return {
        "job_id": job.id,
        "status": job.status,
        "application_source": job.application_source,
        "resume_source": resume_source,
        "linkedin_resume_name": linkedin_resume_name,
        "resume_version_id": app_row.resume_version_id,
        "dry_run": False,
        "needs_user_submit": True,
    }


def confirm_assisted_submission(
    session: Session,
    job: Job,
    user_id: str,
) -> dict[str, Any]:
    """Confirm that the user submitted a READY_TO_SUBMIT Assisted Apply job."""
    app_row = session.scalars(
        select(Application)
        .where(Application.job_id == job.id)
        .order_by(Application.id.desc())
    ).first()
    if app_row is not None:
        app_row.status = ApplicationStatus.SUBMITTED.value
        app_row.dry_run = False
        app_row.submitted_at = utcnow()
    job.application_source = ApplicationSource.APPLIED_BY_APP.value
    transition_job_status(
        session,
        job,
        JobStatus.APPLIED,
        reason="Confirmed submitted via Assisted Apply",
        actor=user_id,
        commit=True,
    )
    return {
        "job_id": job.id,
        "status": job.status,
        "application_source": job.application_source,
    }


def cancel_assisted_submission(
    session: Session,
    job: Job,
    user_id: str,
) -> dict[str, Any]:
    """Cancel a READY_TO_SUBMIT Assisted Apply session and return job to OPEN."""
    transition_job_status(
        session,
        job,
        JobStatus.OPEN,
        reason="Assisted Apply cancelled by user",
        actor=user_id,
        commit=True,
    )
    return {
        "job_id": job.id,
        "status": job.status,
        "application_source": job.application_source,
    }
