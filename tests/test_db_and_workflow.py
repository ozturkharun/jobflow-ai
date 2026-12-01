"""Tests for Phase 1 database schema, Alembic migrations, state machine, and handler registry."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.db.models import Job, StateTransition
from src.db.session import create_db_engine, get_session_factory
from src.workflow import (
    ApplyHandler,
    ExternalNotifyHandler,
    HandlerRegistry,
    InvalidTransitionError,
    JobStatus,
    LinkedInEasyApplyHandler,
    create_default_registry,
    transition_job_status,
)

EXPECTED_TABLES = {
    "companies",
    "candidate_profiles",
    "resume_versions",
    "search_profiles",
    "jobs",
    "job_evaluations",
    "applications",
    "notifications",
    "scan_runs",
    "state_transitions",
}


@pytest.fixture()
def migrated_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Session:
    """Run `alembic upgrade head` on a temporary SQLite DB and yield a Session."""
    db_file = tmp_path / "test_app.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    session_factory = get_session_factory(engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class TestAlembicAndSchema:
    """Verify Alembic migrations and SQLite schema constraints."""

    def test_alembic_upgrade_creates_all_expected_tables(
        self, migrated_session: Session
    ) -> None:
        inspector = inspect(migrated_session.bind)
        tables = set(inspector.get_table_names())
        assert EXPECTED_TABLES.issubset(tables)

    def test_jobs_unique_constraint_per_user_and_source(
        self, migrated_session: Session
    ) -> None:
        base_job = Job(
            user_id="user_a",
            source="linkedin",
            external_job_id="999001",
            title="Python Engineer",
            company_name="Acme",
            url="https://www.linkedin.com/jobs/view/999001/",
        )
        migrated_session.add(base_job)
        migrated_session.commit()

        # Duplicate (user_id, source, external_job_id) must fail
        duplicate = Job(
            user_id="user_a",
            source="linkedin",
            external_job_id="999001",
            title="Python Engineer Duplicate",
            company_name="Acme",
            url="https://www.linkedin.com/jobs/view/999001/",
        )
        migrated_session.add(duplicate)
        with pytest.raises(IntegrityError):
            migrated_session.commit()
        migrated_session.rollback()

        # Same external_job_id with different source is allowed
        different_source = Job(
            user_id="user_a",
            source="indeed",
            external_job_id="999001",
            title="Python Engineer",
            company_name="Acme",
            url="https://indeed.com/viewjob?jk=999001",
        )
        # Same external_job_id with different user_id is allowed
        different_user = Job(
            user_id="user_b",
            source="linkedin",
            external_job_id="999001",
            title="Python Engineer",
            company_name="Acme",
            url="https://www.linkedin.com/jobs/view/999001/",
        )
        migrated_session.add_all([different_source, different_user])
        migrated_session.commit()

        rows = migrated_session.scalars(
            select(Job).where(Job.external_job_id == "999001")
        ).all()
        assert len(rows) == 3


class TestWorkflowStateMachine:
    """Verify strict job status transitions and StateTransition audit logging."""

    def test_valid_transitions_write_audit_rows(
        self, migrated_session: Session
    ) -> None:
        job = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="1001",
            title="Backend Developer",
            company_name="Beta",
            url="https://www.linkedin.com/jobs/view/1001/",
        )
        migrated_session.add(job)
        migrated_session.flush()

        t1 = transition_job_status(
            migrated_session,
            job,
            JobStatus.PREPARING_FORM,
            reason="Passed evaluation",
            actor="evaluator",
        )
        t2 = transition_job_status(
            migrated_session,
            job,
            JobStatus.APPLYING,
            reason="User approved",
            actor="user",
        )
        t3 = transition_job_status(
            migrated_session,
            job,
            JobStatus.APPLIED,
            reason="Submitted",
            actor="engine",
            commit=True,
        )

        assert job.status == JobStatus.APPLIED.value
        assert [t1.to_status, t2.to_status, t3.to_status] == [
            "PREPARING_FORM",
            "APPLYING",
            "APPLIED",
        ]

        audit_rows = migrated_session.scalars(
            select(StateTransition)
            .where(StateTransition.job_id == job.id)
            .order_by(StateTransition.id.asc())
        ).all()
        assert len(audit_rows) == 3
        assert [(r.from_status, r.to_status, r.actor) for r in audit_rows] == [
            ("DISCOVERED", "PREPARING_FORM", "evaluator"),
            ("PREPARING_FORM", "APPLYING", "user"),
            ("APPLYING", "APPLIED", "engine"),
        ]

    def test_invalid_transition_raises_and_does_not_mutate(
        self, migrated_session: Session
    ) -> None:
        job = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="1002",
            title="QA Engineer",
            company_name="Gamma",
            url="https://www.linkedin.com/jobs/view/1002/",
            status=JobStatus.APPLIED.value,
        )
        migrated_session.add(job)
        migrated_session.commit()

        with pytest.raises(InvalidTransitionError):
            transition_job_status(migrated_session, job, JobStatus.APPLYING)

        with pytest.raises(ValueError):
            transition_job_status(migrated_session, job, JobStatus.DISCOVERED)

        assert job.status == JobStatus.APPLIED.value
        audit_rows = migrated_session.scalars(
            select(StateTransition).where(StateTransition.job_id == job.id)
        ).all()
        assert audit_rows == []


class TestHandlerRegistry:
    """Verify ApplyHandler protocol conformance and HandlerRegistry resolution."""

    async def test_default_registry_resolves_linkedin_handlers(self) -> None:
        registry = create_default_registry()

        assert registry.has_handler("linkedin", "easy_apply")
        assert registry.has_handler("LINKEDIN", "EXTERNAL")
        assert not registry.has_handler("linkedin", "unknown")

        easy_handler = registry.resolve("linkedin", "easy_apply")
        ext_handler = registry.resolve("linkedin", "external")

        assert isinstance(easy_handler, LinkedInEasyApplyHandler)
        assert isinstance(easy_handler, ApplyHandler)
        assert isinstance(ext_handler, ExternalNotifyHandler)
        assert isinstance(ext_handler, ApplyHandler)

        dummy_job = Job(
            source="linkedin",
            external_job_id="777",
            title="Staff Engineer",
            company_name="Delta",
            url="https://www.linkedin.com/jobs/view/777/",
        )
        easy_res = await easy_handler.handle(dummy_job)
        ext_res = await ext_handler.handle(dummy_job)

        assert easy_res.status == "dry_run"
        assert easy_res.dry_run is True
        assert ext_res.status == "skipped"
        assert ext_res.dry_run is True

        with pytest.raises(KeyError):
            registry.resolve("indeed", "easy_apply")
