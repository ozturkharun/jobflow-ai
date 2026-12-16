"""Tests for Phase 3.6 rules, LinkedIn search filters, CV delete/preview, approve resume_version_id, and company enrichment."""

from __future__ import annotations

from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlparse

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import inspect

from src.companies.enricher import enrich_pending_companies
from src.core.models import SearchCriteria
from src.db.base import Base
from src.db.models import Application, CandidateProfile, Company, CompanyPolicy, Job, ResumeVersion
from src.db.session import create_db_engine, get_session_factory
from src.engines.linkedin_playwright import _build_search_url
from src.storage.local import LocalStorageBackend
from src.web.app import create_app, get_db_session, get_storage_dep
from src.workflow.state_machine import JobStatus, sync_application_source

T = TypeVar("T", bound=BaseModel)


class TestRulesMigrationAndFilters:
    """Verify .agents/rules/, Alembic company enrichment columns, sync_application_source, and _build_search_url."""

    def test_agent_rules_files_exist(self) -> None:
        root = Path(__file__).resolve().parent.parent
        for name in ("ui-ux-standards.md", "data-modeling.md", "engineering-lessons.md"):
            rule_path = root / ".agents" / "rules" / name
            assert rule_path.exists(), f"Missing {rule_path}"
            assert rule_path.stat().st_size > 50

    def test_alembic_adds_company_enrichment_columns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "enrich_cols.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)

        alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
        cfg = Config(str(alembic_ini))
        cfg.set_main_option("sqlalchemy.url", db_url)
        command.upgrade(cfg, "head")

        engine = create_db_engine(db_url)
        try:
            cols = {c["name"] for c in inspect(engine).get_columns("companies")}
            assert {"linkedin_url", "enrichment_status"}.issubset(cols)
        finally:
            engine.dispose()

    def test_sync_application_source_single_source_of_truth(self) -> None:
        job = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="1",
            title="Dev",
            url="https://linkedin.com/jobs/view/1/",
            status=JobStatus.APPLIED.value,
        )
        assert sync_application_source(job) == "applied_by_app"
        assert job.application_source == "applied_by_app"

        job.status = JobStatus.APPLIED.value
        job.application_source = "already_applied_external"
        assert sync_application_source(job) == "already_applied_external"
        assert job.application_source == "already_applied_external"

        for st in (
            JobStatus.DISCOVERED,
            JobStatus.OPEN,
            JobStatus.SKIPPED_BY_USER,
            JobStatus.FAILED,
        ):
            job.status = st.value
            assert sync_application_source(job) == "not_applied"
            assert job.application_source == "not_applied"

    def test_build_search_url_encodes_advanced_filters(self) -> None:
        criteria = SearchCriteria(
            keywords="Python Engineer",
            location="Istanbul",
            easy_apply_only=True,
            work_types=["remote", "hybrid"],
            job_types=["full_time", "contract"],
            experience_levels=["mid_senior"],
            posted_within_days=7,
            sort_by="recent",
        )
        url = _build_search_url(criteria)
        qs = parse_qs(urlparse(url).query)

        assert qs["f_AL"] == ["true"]
        assert qs["f_WT"] == ["2,3"]
        assert qs["f_JT"] == ["F,C"]
        assert qs["f_E"] == ["4"]
        assert qs["f_TPR"] == [f"r{7 * 86400}"]
        assert qs["sortBy"] == ["DD"]


class TestCVDeletePreviewAndApproveVersion:
    """Verify DELETE /api/cv/versions/{id}, GET /api/cv/preview/{id}, and approve resume_version_id."""

    def test_cv_delete_preview_and_approve_with_resume_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "cv_ops.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = get_session_factory(engine)
        storage = LocalStorageBackend(tmp_path / "storage")
        pdf_path = storage.save_bytes("resumes/default_user/base.pdf", b"%PDF-1.4 base")

        s = session_factory()
        try:
            rv1 = ResumeVersion(
                user_id="default_user",
                name="Base CV",
                is_tailored=False,
                pdf_path=pdf_path,
            )
            rv2 = ResumeVersion(
                user_id="default_user",
                name="Temp CV",
                is_tailored=True,
                pdf_path=pdf_path,
            )
            s.add_all([rv1, rv2])
            s.flush()

            job = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="501",
                title="Python Dev",
                company_name="Acme",
                url="https://linkedin.com/jobs/view/501/",
                status=JobStatus.OPEN.value,
            )
            s.add(job)
            s.flush()
            app_row = Application(
                user_id="default_user",
                job_id=job.id,
                resume_version_id=rv2.id,
                status="pending_approval",
            )
            s.add(app_row)
            s.commit()
            rv1_id, rv2_id, job_id, app_id = rv1.id, rv2.id, job.id, app_row.id
        finally:
            s.close()

        app = create_app()

        def _override_db():
            sess = session_factory()
            try:
                yield sess
            finally:
                sess.close()

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_storage_dep] = lambda: storage

        with TestClient(app) as client:
            # 1. GET /api/cv/preview/{id} -> inline PDF
            prev = client.get(f"/api/cv/preview/{rv1_id}")
            assert prev.status_code == 200
            assert prev.headers["content-type"].startswith("application/pdf")
            assert "inline" in prev.headers.get("content-disposition", "").lower()
            assert prev.content.startswith(b"%PDF")

            # 2. DELETE /api/cv/versions/{id} -> nulls Application.resume_version_id
            del_res = client.delete(f"/api/cv/versions/{rv2_id}")
            assert del_res.status_code == 200
            assert del_res.json()["deleted"] is True

            s_check = session_factory()
            try:
                assert s_check.get(ResumeVersion, rv2_id) is None
                refreshed_app = s_check.get(Application, app_id)
                assert refreshed_app is not None
                assert refreshed_app.resume_version_id is None
            finally:
                s_check.close()

            # 3. POST /api/jobs/{id}/approve with resume_version_id
            app_res = client.post(
                f"/api/jobs/{job_id}/approve",
                json={"resume_version_id": rv1_id},
            )
            assert app_res.status_code == 200

            s_check2 = session_factory()
            try:
                refreshed_app2 = s_check2.get(Application, app_id)
                assert refreshed_app2 is not None
                assert refreshed_app2.resume_version_id == rv1_id
            finally:
                s_check2.close()

        engine.dispose()

    def test_delete_last_cv_resets_profile_is_confirmed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "cv_reconcile.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = get_session_factory(engine)
        storage = LocalStorageBackend(tmp_path / "storage_rec")
        pdf_path = storage.save_bytes("resumes/default_user/only.pdf", b"%PDF-1.4 only")

        s = session_factory()
        try:
            prof = CandidateProfile(
                user_id="default_user",
                full_name="Ada",
                raw_cv_path=pdf_path,
                parsed_resume_json={"full_name": "Ada"},
                is_confirmed=True,
            )
            rv = ResumeVersion(
                user_id="default_user",
                name="Only CV",
                is_tailored=False,
                pdf_path=pdf_path,
            )
            s.add_all([prof, rv])
            s.commit()
            rv_id, prof_id = rv.id, prof.id
        finally:
            s.close()

        app = create_app()

        def _override_db():
            sess = session_factory()
            try:
                yield sess
            finally:
                sess.close()

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_storage_dep] = lambda: storage

        with TestClient(app) as client:
            st_before = client.get("/api/cv/status").json()
            assert st_before["is_confirmed"] is True

            del_res = client.delete(f"/api/cv/versions/{rv_id}")
            assert del_res.status_code == 200
            assert del_res.json()["deleted"] is True
            assert del_res.json()["remaining"] == 0

            st_after = client.get("/api/cv/status").json()
            assert st_after["is_confirmed"] is False
            assert st_after["versions_count"] == 0

        s2 = session_factory()
        try:
            refreshed = s2.get(CandidateProfile, prof_id)
            assert refreshed is not None
            assert refreshed.is_confirmed is False
        finally:
            s2.close()
            engine.dispose()


class TestCompanyEnrichmentWorker:
    """Verify enrich_pending_companies() transitions pending -> enriching -> completed."""

    async def test_enrich_pending_companies_merges_linkedin_and_ai(
        self, tmp_path: Path
    ) -> None:
        db_file = tmp_path / "enrich_worker.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = get_session_factory(engine)

        s = session_factory()
        try:
            comp = Company(
                user_id="default_user",
                name="CloudScale",
                linkedin_url="https://www.linkedin.com/company/cloudscale/",
                enrichment_status="pending",
            )
            pol = CompanyPolicy(
                user_id="default_user",
                filter_mode="auto_qualify",
                whitelist_prompt="Global SaaS product companies",
                auto_add=True,
            )
            s.add_all([comp, pol])
            s.commit()
            comp_id = comp.id
        finally:
            s.close()

        class _FakeEnrichEngine:
            async def fetch_company_about(self, url: str) -> dict[str, Any]:
                return {
                    "industry": "Software Development",
                    "company_size": "201-500 employees",
                    "headquarters": "London, UK",
                    "about": "CloudScale builds global developer tools.",
                }

            async def close(self) -> None:
                return None

        class _FakeEnrichLLM:
            model = "fake-enrich-llm"

            async def generate_text(
                self, prompt: str, *, system: str | None = None, temperature: float = 0.2
            ) -> str:
                return "OK"

            async def generate_json(
                self, prompt: str, schema: type[T], *, system: str | None = None, temperature: float = 0.1
            ) -> T:
                return schema.model_validate(
                    {
                        "decision": "whitelist",
                        "confidence": 92,
                        "reasoning": "Global SaaS product company.",
                        "extracted_profile": {"company_type": "SaaS"},
                    }
                )

        count = await enrich_pending_companies(
            session_factory,
            "default_user",
            lambda: _FakeEnrichEngine(),
            lambda: _FakeEnrichLLM(),
        )
        assert count == 1

        s2 = session_factory()
        try:
            updated = s2.get(Company, comp_id)
            assert updated is not None
            assert updated.enrichment_status == "completed"
            profile = updated.company_profile_json or {}
            assert profile.get("linkedin", {}).get("industry") == "Software Development"
            assert profile.get("linkedin", {}).get("company_size") == "201-500 employees"
            assert profile.get("ai", {}).get("decision") == "whitelist"
            assert updated.is_whitelisted is True
        finally:
            s2.close()
            engine.dispose()
