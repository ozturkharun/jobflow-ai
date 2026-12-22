"""Tests for Phase 3.3 Assisted Apply service, QA memory wiring, safe DRY_RUN, and enrichment cap."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.apply.form_filler import FormFiller
from src.apply.qa_memory import save_qa_memory
from src.companies.enricher import enrich_pending_companies
from src.config import parse_safe_bool
from src.core.models import ApplyFlowSpec, FormField
from src.db.base import Base
from src.db.models import Company, Job, QAMemory
from src.resume.schemas import CanonicalResume
from src.system_settings import SystemRuntimeSettings, save_system_runtime_settings
from src.web.app import create_app, get_db_session
from src.workflow.state_machine import JobStatus, recover_stale_applying_jobs


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "p33.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    app = create_app()

    def _override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db_session] = _override_db
    return app, factory, engine


def test_parse_safe_bool_typo_stays_true():
    assert parse_safe_bool("ture", default=True) is True
    assert parse_safe_bool("yes", default=True) is True
    assert parse_safe_bool("", default=True) is True
    assert parse_safe_bool(None, default=True) is True
    assert parse_safe_bool("false", default=True) is False
    assert parse_safe_bool("0", default=True) is False
    assert parse_safe_bool("off", default=True) is False


def test_form_filler_reads_qa_memory_and_increments_usage(tmp_path: Path):
    db_path = tmp_path / "qa.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    async def _run():
        with factory() as s:
            save_qa_memory(s, "u1", "Expected Salary", "120000 TRY", commit=True)
            spec = ApplyFlowSpec(
                job_url="https://linkedin.com/jobs/view/1/",
                is_easy_apply=True,
                fields=[
                    FormField(
                        field_id="f_salary",
                        label="Expected Salary *",
                        field_type="text",
                        required=True,
                    )
                ],
            )
            plan = await FormFiller(llm=None).fill_form(
                spec,
                CanonicalResume(full_name="Ada"),
                session=s,
                user_id="u1",
            )
            assert plan.answers.answers["f_salary"] == "120000 TRY"
            assert plan.field_sources["f_salary"] == "qa_memory"
            row = s.query(QAMemory).one()
            assert row.usage_count == 2

    try:
        asyncio.run(_run())
    finally:
        engine.dispose()


def test_assisted_apply_honest_dry_run_and_ready_to_submit_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app, factory, engine = _make_app(tmp_path, monkeypatch)
    try:
        with factory() as s:
            j = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="aa-1",
                title="Data Lead",
                company_name="Acme",
                url="https://www.linkedin.com/jobs/view/100/",
                apply_type="easy_apply",
                status=JobStatus.OPEN.value,
            )
            s.add(j)
            s.commit()
            jid = j.id

        # 1. Dry-run stays OPEN (never fake APPLIED)
        save_system_runtime_settings(SystemRuntimeSettings(dry_run=True))
        with TestClient(app) as client:
            r_dry = client.post(f"/api/jobs/{jid}/approve", json={})
            assert r_dry.status_code == 200
            assert r_dry.json()["status"] == JobStatus.OPEN.value
            assert r_dry.json()["dry_run"] is True

        # 2. Live Assisted Apply -> READY_TO_SUBMIT -> cancel-ready -> OPEN
        save_system_runtime_settings(SystemRuntimeSettings(dry_run=False))
        with TestClient(app) as client:
            r_live = client.post(f"/api/jobs/{jid}/approve", json={})
            assert r_live.status_code == 200
            assert r_live.json()["status"] == JobStatus.READY_TO_SUBMIT.value
            assert r_live.json()["needs_user_submit"] is True

            r_cancel = client.post(f"/api/jobs/{jid}/cancel-ready")
            assert r_cancel.status_code == 200
            assert r_cancel.json()["status"] == JobStatus.OPEN.value

            # 3. Live -> READY_TO_SUBMIT -> confirm-submitted -> APPLIED
            r_live2 = client.post(f"/api/jobs/{jid}/approve", json={})
            assert r_live2.status_code == 200
            assert r_live2.json()["status"] == JobStatus.READY_TO_SUBMIT.value

            r_conf = client.post(f"/api/jobs/{jid}/confirm-submitted")
            assert r_conf.status_code == 200
            assert r_conf.json()["status"] == JobStatus.APPLIED.value
            assert r_conf.json()["application_source"] == "applied_by_app"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_startup_recovery_resets_ready_to_submit_to_open(tmp_path: Path):
    db_path = tmp_path / "rec.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory() as s:
            j = Job(
                user_id="u1",
                source="linkedin",
                external_job_id="rs-1",
                title="Ready Role",
                company_name="Acme",
                url="https://example.com/rs",
                apply_type="easy_apply",
                status=JobStatus.READY_TO_SUBMIT.value,
            )
            s.add(j)
            s.commit()
            jid = j.id
            recovered = recover_stale_applying_jobs(s, commit=True)
            assert recovered == [jid]
            s.refresh(j)
            assert j.status == JobStatus.OPEN.value
    finally:
        engine.dispose()


def test_enrich_pending_companies_respects_max_cap(tmp_path: Path):
    db_path = tmp_path / "enr.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    class _FakeEngine:
        async def fetch_company_about(self, url: str):
            return {"industry": "Tech"}

        async def close(self):
            pass

    async def _run():
        with factory() as s:
            for i in range(8):
                s.add(
                    Company(
                        user_id="u1",
                        name=f"Co{i}",
                        linkedin_url=f"https://www.linkedin.com/company/co{i}/",
                        enrichment_status="pending",
                    )
                )
            # Company without linkedin_url must be ignored
            s.add(Company(user_id="u1", name="NoUrl", enrichment_status="pending"))
            s.commit()

        count = await enrich_pending_companies(factory, "u1", _FakeEngine, max_companies=3)
        assert count == 3

    try:
        asyncio.run(_run())
    finally:
        engine.dispose()
