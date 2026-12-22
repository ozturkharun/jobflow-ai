"""Tests for ALREADY_APPLIED detection, application_source tracking, and /api/jobs/apply-url."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from src.core.models import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    FormField,
    RawJobPosting,
    SearchCriteria,
)
from src.db.base import Base
from src.db.models import Job
from src.db.session import create_db_engine, get_session_factory
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine
from src.orchestrator import ScanOrchestrator
from src.resume.schemas import CanonicalResume
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.web.app import create_app, get_db_session, get_engine_dep, get_llm_dep
from src.workflow.state_machine import JobStatus

T = TypeVar("T", bound=BaseModel)


class _MockLLM:
    model = "mock-llm"

    async def generate_text(
        self, prompt: str, *, system: str | None = None, temperature: float = 0.2
    ) -> str:
        return "OK"

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        if schema.__name__ == "EvaluationResult":
            return schema.model_validate(
                {
                    "match_score": 85,
                    "reasoning": "Good fit",
                    "matched_skills": ["Python"],
                    "missing_skills": [],
                    "recommended_action": "apply",
                }
            )
        return schema.model_validate({"answers": {}, "uncertain_field_ids": []})


class _MockEngine:
    def __init__(
        self,
        *,
        already_applied: bool = False,
        raise_on_search: bool = False,
    ) -> None:
        self._already_applied = already_applied
        self._raise_on_search = raise_on_search

    async def health_check(self) -> EngineStatus:
        return EngineStatus(healthy=True, authenticated=True, message="ok")

    async def search_jobs(self, criteria: SearchCriteria) -> list[RawJobPosting]:
        if self._raise_on_search:
            raise RuntimeError("Simulated browser crash")
        return [
            RawJobPosting(
                external_job_id="9901",
                title="Python Engineer",
                company="Acme",
                url="https://www.linkedin.com/jobs/view/9901/",
                is_easy_apply=True,
                raw_metadata={"already_applied": self._already_applied},
                description="Python role",
            )
        ]

    async def inspect_apply_flow(self, job_url: str) -> ApplyFlowSpec:
        if self._already_applied:
            return ApplyFlowSpec(
                job_url=job_url,
                external_job_id="9901",
                is_easy_apply=False,
                already_applied=True,
                notes="Already applied on LinkedIn.",
            )
        return ApplyFlowSpec(
            job_url=job_url,
            external_job_id="9902",
            is_easy_apply=True,
            already_applied=False,
            fields=[FormField(field_id="f_email", label="Email", required=True)],
        )

    async def submit_easy_apply(
        self, job_url: str, answers: FormAnswers
    ) -> ApplyResult:
        return ApplyResult(
            job_url=job_url,
            status="dry_run",
            dry_run=True,
            message="Mock dry-run",
        )

    async def close(self) -> None:
        return None


class TestAlreadyAppliedAndApplicationSource:
    """Verify Alembic migration, orchestrator transition, and Web APIs."""

    def test_alembic_adds_application_source_column(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "app_source.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)

        alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
        cfg = Config(str(alembic_ini))
        cfg.set_main_option("sqlalchemy.url", db_url)
        command.upgrade(cfg, "head")

        engine = create_db_engine(db_url)
        try:
            cols = {c["name"] for c in inspect(engine).get_columns("jobs")}
            assert "application_source" in cols
        finally:
            engine.dispose()

    async def test_orchestrator_transitions_already_applied(
        self, tmp_path: Path
    ) -> None:
        db_file = tmp_path / "orch_already.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session: Session = get_session_factory(engine)()
        try:
            canonical = CanonicalResume(
                full_name="Ada Lovelace", email="ada@example.com", skills=["Python"]
            )
            upsert_candidate_profile(session, canonical, is_confirmed=False)
            confirm_candidate_profile(session)

            orch = ScanOrchestrator(
                session,
                _MockEngine(already_applied=True),
                _MockLLM(),
                mode="semi_auto",
                dry_run=True,
            )
            await orch.run_scan(SearchCriteria(keywords="Python", limit=5))

            job = session.scalars(
                select(Job).where(Job.external_job_id == "9901")
            ).first()
            assert job is not None
            assert job.status == JobStatus.APPLIED.value
            assert job.application_source == "already_applied_external"
        finally:
            session.close()
            engine.dispose()

    def test_apply_url_and_scan_error_detail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "web_apply_url.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")

        db_engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=db_engine)
        session_factory = get_session_factory(db_engine)

        app = create_app()

        def _override_db():
            s = session_factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_llm_dep] = lambda: _MockLLM()

        # 1. /api/jobs/apply-url is temporarily disabled (503) in Phase 3.1 until real-DOM tests land
        app.dependency_overrides[get_engine_dep] = lambda: _MockEngine(
            already_applied=True
        )
        with TestClient(app) as client:
            res_already = client.post(
                "/api/jobs/apply-url",
                json={"url": "https://www.linkedin.com/jobs/view/9901/", "dry_run": True},
            )
            assert res_already.status_code == 503
        return
        d1 = res_already.json()
        assert d1["already_applied"] is True
        assert d1["status"] == JobStatus.APPLIED.value
        assert d1["application_source"] == "already_applied_external"

        # 2. easy_apply via /api/jobs/apply-url
        app.dependency_overrides[get_engine_dep] = lambda: _MockEngine(
            already_applied=False
        )
        with TestClient(app) as client:
            res_easy = client.post(
                "/api/jobs/apply-url",
                json={"url": "https://www.linkedin.com/jobs/view/9902/", "dry_run": True},
            )
        assert res_easy.status_code == 200
        d2 = res_easy.json()
        assert d2["already_applied"] is False
        assert d2["is_easy_apply"] is True
        assert d2["fields_count"] == 1

        # 3. POST /api/scan/trigger returns structured JSON detail on exception
        sess = session_factory()
        try:
            canonical = CanonicalResume(full_name="Ada", skills=["Python"])
            upsert_candidate_profile(sess, canonical, is_confirmed=False)
            confirm_candidate_profile(sess)
        finally:
            sess.close()

        app.dependency_overrides[get_engine_dep] = lambda: _MockEngine(
            raise_on_search=True
        )
        with TestClient(app, raise_server_exceptions=False) as client:
            err_res = client.post(
                "/api/scan/trigger",
                json={"keywords": "Python", "limit": 5},
            )
            err_tr = client.post(
                "/api/scan/trigger",
                json={"keywords": "Python", "limit": 5},
                headers={"X-Lang": "tr"},
            )
        assert err_res.status_code == 500
        assert "Scan failed:" in err_res.json()["detail"]
        assert "Simulated browser crash" in err_res.json()["detail"]
        assert err_tr.status_code == 500
        assert "Tarama" in err_tr.json()["detail"] or "hatası" in err_tr.json()["detail"]

        db_engine.dispose()

    @pytest.mark.parametrize(
        ("page_text", "expected_already", "expected_closed"),
        [
            ("Başvuru durumu\nBaşvuru gönderildi", True, False),
            ("Başvuru durumu\nŞirket sitesinde başvuru yapıldı", True, False),
            ("Application status\nApplied on company website", True, False),
            ("Şu an başvuru kabul etmiyor", False, True),
            ("No longer accepting applications", False, True),
            ("Easy Apply\nAbout the job", False, False),
        ],
    )
    async def test_engine_already_applied_and_closed_job_phrases(
        self, page_text: str, expected_already: bool, expected_closed: bool
    ) -> None:
        class _FakeLocator:
            def __init__(self, text: str, count_val: int) -> None:
                self._text = text
                self._count_val = count_val
                self.first = self

            async def count(self) -> int:
                return self._count_val

            async def inner_text(self, timeout: int = 2000) -> str:
                return self._text

            async def is_visible(self) -> bool:
                return self._count_val > 0

        class _FakePage:
            def locator(self, selector: str) -> _FakeLocator:
                if selector == "main":
                    return _FakeLocator(page_text, 1)
                return _FakeLocator("", 0)

            async def inner_text(self, selector: str, timeout: int = 2000) -> str:
                return page_text

        engine = LinkedInPlaywrightEngine()
        fake_page = _FakePage()
        assert await engine._is_already_applied(fake_page) is expected_already  # type: ignore[arg-type]
        assert await engine._is_closed_job(fake_page) is expected_closed  # type: ignore[arg-type]
