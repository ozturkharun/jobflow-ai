"""Tests for Phase 4.2: LLM usage tracking, cached outreach drafts, CRM analytics, and batch serialization."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.apply.outreach import OutreachDraft
from src.db.base import Base, utcnow
from src.db.models import Application, CandidateProfile, Company, Job, JobEvaluation, ResumeVersion
from src.llm.usage import get_llm_usage_summary, record_llm_usage
from src.resume.schemas import CanonicalResume
from src.web.app import create_app, get_db_session, get_llm_dep
from src.workflow.state_machine import ApplicationSource, JobStatus


class _CountingOutreachLLM:
    provider = "gemini"
    model = "gemini-3.5-flash"

    def __init__(self) -> None:
        self.calls = 0

    async def generate_json(self, prompt, schema, system="", temperature=0.0):
        self.calls += 1
        return OutreachDraft(
            cover_letter=f"Draft #{self.calls} cover letter.",
            recruiter_message=f"Draft #{self.calls} recruiter intro.",
        )


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, llm=None):
    db_path = tmp_path / "p42.db"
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
    if llm is not None:
        app.dependency_overrides[get_llm_dep] = lambda: llm
    return app, factory, engine


def test_llm_usage_tracker_accumulates_and_estimates_cost():
    record_llm_usage("job_matcher", "gemini", "gemini-3.5-flash", input_tokens=1000, output_tokens=500)
    record_llm_usage("outreach", "openai", "gpt-4o-mini", input_tokens=2000, output_tokens=1000)
    summary = get_llm_usage_summary()
    assert summary["total_calls"] == 2
    assert summary["input_tokens"] == 3000
    assert summary["output_tokens"] == 1500
    assert summary["estimated_cost_usd"] > 0
    assert summary["by_feature"]["job_matcher"]["calls"] == 1
    assert summary["by_feature"]["outreach"]["calls"] == 1


def test_outreach_caches_and_force_regenerates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    llm = _CountingOutreachLLM()
    app, factory, engine = _make_app(tmp_path, monkeypatch, llm=llm)
    try:
        with factory() as s:
            s.add(
                CandidateProfile(
                    user_id="default_user",
                    full_name="Ada Lovelace",
                    is_confirmed=True,
                    parsed_resume_json=CanonicalResume(full_name="Ada Lovelace").model_dump(),
                )
            )
            j = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="out-1",
                title="AI Engineer",
                company_name="Acme",
                url="https://example.com/out1",
            )
            s.add(j)
            s.commit()
            jid = j.id

        with TestClient(app) as client:
            r1 = client.post(f"/api/jobs/{jid}/outreach", json={"lang": "en"})
            assert r1.status_code == 200
            assert r1.json()["cached"] is False
            assert r1.json()["cover_letter"] == "Draft #1 cover letter."
            assert llm.calls == 1

            # Second call hits cache -> no LLM call
            r2 = client.post(f"/api/jobs/{jid}/outreach", json={"lang": "en"})
            assert r2.status_code == 200
            assert r2.json()["cached"] is True
            assert llm.calls == 1

            # force=True regenerates
            r3 = client.post(f"/api/jobs/{jid}/outreach", json={"lang": "en", "force": True})
            assert r3.status_code == 200
            assert r3.json()["cached"] is False
            assert r3.json()["cover_letter"] == "Draft #2 cover letter."
            assert llm.calls == 2

            usage = client.get("/api/settings/ai/usage").json()
            assert usage["by_feature"]["outreach"]["calls"] == 2
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_analytics_summary_and_batch_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app, factory, engine = _make_app(tmp_path, monkeypatch)
    try:
        with factory() as s:
            c = Company(user_id="default_user", name="Acme")
            s.add(c)
            s.flush()
            prof = CandidateProfile(user_id="default_user", full_name="Ada")
            s.add(prof)
            s.flush()
            rv = ResumeVersion(user_id="default_user", candidate_profile_id=prof.id, name="Main CV")
            s.add(rv)
            s.flush()
            j1 = Job(
                user_id="default_user",
                company_id=c.id,
                source="linkedin",
                external_job_id="a-1",
                title="Role 1",
                company_name="Acme",
                url="https://example.com/a1",
                status=JobStatus.APPLIED.value,
                application_source=ApplicationSource.APPLIED_BY_APP.value,
            )
            j2 = Job(
                user_id="default_user",
                company_id=c.id,
                source="linkedin",
                external_job_id="a-2",
                title="Role 2",
                company_name="Acme",
                url="https://example.com/a2",
                status=JobStatus.OPEN.value,
            )
            s.add_all([j1, j2])
            s.flush()
            s.add(JobEvaluation(job_id=j1.id, score=80, decision="match", reasoning="ok"))
            s.add(JobEvaluation(job_id=j2.id, score=60, decision="review", reasoning="ok"))
            s.add(
                Application(
                    user_id="default_user",
                    job_id=j1.id,
                    resume_version_id=rv.id,
                    status="submitted",
                    dry_run=False,
                    submitted_at=utcnow(),
                )
            )
            s.commit()

        with TestClient(app) as client:
            # Batch serializer returns both jobs cleanly with evaluations & companies
            jobs = client.get("/api/jobs").json()["jobs"]
            assert len(jobs) == 2
            assert all(j["company"]["name"] == "Acme" for j in jobs)

            an = client.get("/api/analytics/summary")
            assert an.status_code == 200
            body = an.json()
            assert body["funnel"]["total_jobs"] == 2
            assert body["funnel"]["applied"] == 1
            assert body["funnel"]["applied_by_app"] == 1
            assert body["funnel"]["open"] == 1
            assert body["avg_match_score"] == 70.0
            assert body["top_companies"][0]["company_name"] == "Acme"
            assert body["cv_ab_stats"][0]["name"] == "Main CV"
            assert body["cv_ab_stats"][0]["submitted_count"] == 1
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
