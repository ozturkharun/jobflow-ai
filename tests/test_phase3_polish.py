"""Tests for Phase 3.5 polish: JobEvaluator summary_lang and new Web Panel APIs."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.apply.qa_memory import save_qa_memory
from src.core.models import RawJobPosting
from src.db.base import Base
from src.db.models import Job, ScanRun
from src.db.session import create_db_engine, get_session_factory
from src.matching.evaluator import JobEvaluator
from src.resume.schemas import CanonicalResume
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.resume.tailor import tailor_resume_for_job
from src.storage.local import LocalStorageBackend
from src.web.app import create_app, get_db_session, get_llm_dep, get_storage_dep
from src.workflow.state_machine import JobStatus, transition_job_status

T = TypeVar("T", bound=BaseModel)


class _CapturingLLM:
    """Mock LLMProvider capturing prompts and returning valid structured JSON."""

    model = "capturing-llm"

    def __init__(self) -> None:
        self.last_prompt: str = ""
        self.last_system: str | None = None

    async def generate_text(
        self, prompt: str, *, system: str | None = None, temperature: float = 0.2
    ) -> str:
        return "ok"

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        self.last_prompt = prompt
        self.last_system = system
        if schema.__name__ == "EvaluationResult":
            return schema.model_validate(
                {
                    "match_score": 82,
                    "reasoning": "Adayın Python ve FastAPI deneyimi güçlü.",
                    "matched_skills": ["Python", "FastAPI"],
                    "missing_skills": [],
                    "recommended_action": "apply",
                }
            )
        return schema.model_validate(
            {
                "summary": "Tailored summary.",
                "highlighted_skills": ["Python"],
                "tailored_experiences": [],
                "notes": "",
            }
        )


class TestEvaluatorSummaryLang:
    """Verify JobEvaluator passes summary_lang instruction in prompt."""

    async def test_evaluator_passes_summary_lang_tr(self) -> None:
        llm = _CapturingLLM()
        evaluator = JobEvaluator(llm, min_match_score=60, summary_lang="tr")
        job = RawJobPosting(
            external_job_id="901",
            title="Python Engineer",
            company="Acme",
            url="https://linkedin.com/jobs/view/901/",
            description="Build Python APIs",
        )
        resume = CanonicalResume(full_name="Ada", skills=["Python"])
        res = await evaluator.evaluate(job, resume)

        assert res.match_score == 82
        combined = f"{llm.last_system or ''}\n{llm.last_prompt}".lower()
        assert "tr" in combined or "turkish" in combined or "türkçe" in combined


class TestPhase3PolishWebAPIs:
    """Verify new Phase 3.5 Web Panel APIs via TestClient."""

    async def test_cv_versions_download_qa_memory_runs_and_transitions(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_file = tmp_path / "polish.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = get_session_factory(engine)
        storage = LocalStorageBackend(tmp_path / "files")
        llm = _CapturingLLM()

        app = create_app()

        def _override_db():
            s = session_factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_llm_dep] = lambda: llm
        app.dependency_overrides[get_storage_dep] = lambda: storage

        session: Session = session_factory()
        try:
            canonical = CanonicalResume(
                full_name="Ada Lovelace",
                email="ada@example.com",
                skills=["Python", "FastAPI"],
            )
            upsert_candidate_profile(session, canonical, is_confirmed=False)
            confirm_candidate_profile(session)

            job = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="701",
                title="Senior Python Dev",
                company_name="TechCo",
                url="https://linkedin.com/jobs/view/701/",
                description="FastAPI + SQLAlchemy",
            )
            session.add(job)
            session.flush()
            transition_job_status(
                session, job, JobStatus.PREPARING_FORM, reason="Matched", actor="system"
            )
            transition_job_status(
                session,
                job,
                JobStatus.AWAITING_APPROVAL,
                reason="Form ready",
                actor="system",
            )

            qa = save_qa_memory(session, "default_user", "Notice Period", "2 weeks")
            run = ScanRun(
                user_id="default_user",
                source="linkedin",
                status="completed",
                jobs_found=5,
                jobs_new=1,
            )
            session.add(run)
            session.commit()

            tailored_ver = await tailor_resume_for_job(
                session, llm, storage, "default_user", job.id
            )
            job_id = job.id
            qa_id = qa.id
            tailored_id = tailored_ver.id
        finally:
            session.close()

        with TestClient(app) as client:
            # 1. GET /api/cv/versions & GET /api/cv/download/{version_id}
            ver_res = client.get("/api/cv/versions")
            assert ver_res.status_code == 200
            versions = ver_res.json()["versions"]
            assert any(v["id"] == tailored_id and v["is_tailored"] for v in versions)

            dl_res = client.get(f"/api/cv/download/{tailored_id}")
            assert dl_res.status_code == 200
            assert dl_res.headers["content-type"].startswith("application/pdf")
            assert dl_res.content.startswith(b"%PDF")

            # 2. GET /api/qa-memory & DELETE /api/qa-memory/{id}
            qa_list = client.get("/api/qa-memory")
            assert qa_list.status_code == 200
            assert any(item["id"] == qa_id for item in qa_list.json()["items"])

            qa_del = client.delete(f"/api/qa-memory/{qa_id}")
            assert qa_del.status_code == 200
            assert qa_del.json()["deleted"] is True

            qa_after = client.get("/api/qa-memory").json()["items"]
            assert all(item["id"] != qa_id for item in qa_after)

            # 3. GET /api/scan/runs
            runs_res = client.get("/api/scan/runs")
            assert runs_res.status_code == 200
            assert len(runs_res.json()["runs"]) == 1
            assert runs_res.json()["runs"][0]["status"] == "completed"

            # 4. GET /api/jobs/{id}/transitions
            tr_res = client.get(f"/api/jobs/{job_id}/transitions")
            assert tr_res.status_code == 200
            transitions = tr_res.json()["transitions"]
            assert [(t["from_status"], t["to_status"]) for t in transitions] == [
                ("DISCOVERED", "PREPARING_FORM"),
                ("PREPARING_FORM", "AWAITING_APPROVAL"),
            ]
