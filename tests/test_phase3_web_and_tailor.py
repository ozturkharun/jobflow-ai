"""Tests for Phase 3 Alembic migrations, auth, storage, Q&A memory, CV tailoring, and Web Panel."""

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

from src.apply.qa_memory import lookup_qa_memory, normalize_question, save_qa_memory
from src.db.base import Base
from src.db.models import (
    Application,
    Company,
    Job,
    Notification,
    QAMemory,
    ResumeVersion,
)
from src.db.session import create_db_engine, get_session_factory
from src.resume.schemas import CanonicalResume
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.resume.tailor import tailor_resume_for_job
from src.storage.local import LocalStorageBackend
from src.web.app import create_app, get_db_session, get_llm_dep, get_storage_dep
from src.workflow.state_machine import JobStatus

T = TypeVar("T", bound=BaseModel)


class _Phase3FakeLLM:
    """Deterministic LLMProvider for Phase 3 CV parse and tailoring tests."""

    model = "fake-phase3-llm"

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
        if schema.__name__ == "CanonicalResume":
            return schema.model_validate(
                {
                    "full_name": "Grace Hopper",
                    "email": "grace@example.com",
                    "phone": "+1 555 0199",
                    "location": "New York",
                    "summary": "Compiler pioneer and Python engineer.",
                    "years_of_experience": 8,
                    "skills": ["Python", "FastAPI", "SQLAlchemy"],
                }
            )
        # TailoredResumeContent
        return schema.model_validate(
            {
                "summary": "Tailored Python & FastAPI summary.",
                "highlighted_skills": ["Python", "FastAPI"],
                "tailored_experiences": [],
                "notes": "Grounded in CanonicalResume.",
            }
        )


@pytest.fixture()
def phase3_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Session:
    """Run `alembic upgrade head` on a temp SQLite DB and yield a Session."""
    db_file = tmp_path / "phase3.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    alembic_ini = Path(__file__).resolve().parent.parent / "alembic.ini"
    cfg = Config(str(alembic_ini))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    engine = create_db_engine(db_url)
    session = get_session_factory(engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class TestPhase3MigrationsStorageAndTailor:
    """Verify Alembic Phase 3 tables, LocalStorageBackend, QAMemory, and CV tailoring."""

    def test_alembic_creates_users_and_qa_memories(self, phase3_db: Session) -> None:
        tables = set(inspect(phase3_db.bind).get_table_names())
        assert {"users", "qa_memories"}.issubset(tables)

    def test_local_storage_and_qa_memory(self, tmp_path: Path, phase3_db: Session) -> None:
        storage = LocalStorageBackend(tmp_path / "files")
        saved = storage.save_bytes("resumes/test.pdf", b"%PDF-1.4 sample")
        assert Path(saved).exists()
        assert storage.exists("resumes/test.pdf")
        assert storage.read_bytes("resumes/test.pdf") == b"%PDF-1.4 sample"

        with pytest.raises(ValueError):
            storage.save_bytes("../../escape.txt", b"nope")

        assert normalize_question("Expected Salary? *") == "expected salary"
        save_qa_memory(phase3_db, "default_user", "Expected Salary? *", "120000", commit=True)
        assert lookup_qa_memory(phase3_db, "default_user", "Expected Salary") == "120000"
        assert lookup_qa_memory(phase3_db, "default_user", "Unknown Question") is None

    async def test_tailor_resume_generates_valid_pdf_and_version(
        self, tmp_path: Path, phase3_db: Session
    ) -> None:
        canonical = CanonicalResume(
            full_name="Grace Hopper",
            email="grace@example.com",
            skills=["Python", "FastAPI"],
            summary="Senior engineer.",
        )
        upsert_candidate_profile(phase3_db, canonical, is_confirmed=False)
        confirm_candidate_profile(phase3_db)

        job = Job(
            user_id="default_user",
            source="linkedin",
            external_job_id="55501",
            title="Senior Python Engineer",
            company_name="Acme",
            url="https://linkedin.com/jobs/view/55501/",
            description="Build FastAPI microservices.",
        )
        phase3_db.add(job)
        phase3_db.commit()

        storage = LocalStorageBackend(tmp_path / "tailored")
        ver = await tailor_resume_for_job(
            phase3_db, _Phase3FakeLLM(), storage, "default_user", job.id
        )
        assert ver.is_tailored is True
        assert ver.job_id == job.id
        assert ver.pdf_path is not None
        pdf_bytes = Path(ver.pdf_path).read_bytes()
        assert pdf_bytes.startswith(b"%PDF")


class TestPhase3WebPanel:
    """Verify AUTH_MODE=none vs local_jwt and end-to-end Web Panel workflows."""

    def _build_client(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, auth_mode: str
    ) -> tuple[TestClient, Session]:
        db_file = tmp_path / f"web_{auth_mode}.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", auth_mode)
        monkeypatch.setenv("JWT_SECRET", "test-secret-key-at-least-32-bytes-long")

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session_factory = get_session_factory(engine)
        storage = LocalStorageBackend(tmp_path / f"storage_{auth_mode}")

        app = create_app()

        def _override_db():
            s = session_factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_llm_dep] = lambda: _Phase3FakeLLM()
        app.dependency_overrides[get_storage_dep] = lambda: storage

        return TestClient(app), session_factory()

    def test_auth_mode_none_vs_local_jwt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client_none, sess_none = self._build_client(tmp_path, monkeypatch, auth_mode="none")
        try:
            res = client_none.get("/api/auth/me")
            assert res.status_code == 200
            assert res.json()["user_id"] == "default_user"
        finally:
            sess_none.close()

        client_jwt, sess_jwt = self._build_client(tmp_path, monkeypatch, auth_mode="local_jwt")
        try:
            assert client_jwt.get("/api/auth/me").status_code == 401
            assert client_jwt.get("/api/settings").status_code == 401

            reg = client_jwt.post(
                "/api/auth/register",
                json={"email": "user@example.com", "password": "password123", "full_name": "User"},
            )
            assert reg.status_code == 200
            token = reg.json()["access_token"]
            user_id = reg.json()["user_id"]

            login = client_jwt.post(
                "/api/auth/login",
                json={"email": "user@example.com", "password": "password123"},
            )
            assert login.status_code == 200

            me = client_jwt.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
            assert me.status_code == 200
            assert me.json()["user_id"] == user_id
        finally:
            sess_jwt.close()

    def test_end_to_end_web_workflow(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client, session = self._build_client(tmp_path, monkeypatch, auth_mode="none")
        try:
            # 1. CV upload & confirm
            up = client.post(
                "/api/cv/upload",
                files={"file": ("cv.txt", b"Grace Hopper\nPython Engineer", "text/plain")},
            )
            assert up.status_code == 200
            assert up.json()["is_confirmed"] is False

            conf = client.post("/api/cv/confirm", json={})
            assert conf.status_code == 200
            assert conf.json()["is_confirmed"] is True

            # 2. Seed jobs (NEEDS_HUMAN_INPUT & AWAITING_APPROVAL) + Notification
            job_human = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="801",
                title="Python Architect",
                company_name="GoodCo",
                url="https://linkedin.com/jobs/view/801/",
                status=JobStatus.NEEDS_HUMAN_INPUT.value,
            )
            job_skip = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="802",
                title="Data Engineer",
                company_name="SkipCo",
                url="https://linkedin.com/jobs/view/802/",
                status=JobStatus.OPEN.value,
            )
            session.add_all([job_human, job_skip])
            session.flush()
            session.add(
                Application(
                    user_id="default_user",
                    job_id=job_human.id,
                    status="needs_human_input",
                    form_snapshot={
                        "answers": {"job_url": job_human.url, "answers": {}, "dry_run": True},
                        "unanswered_fields": ["Notice Period"],
                    },
                )
            )
            notif = Notification(
                user_id="default_user",
                job_id=job_human.id,
                channel="web",
                title="Action needed",
                message="Answer required field",
            )
            session.add(notif)
            session.commit()

            # 3. List jobs
            jobs_res = client.get("/api/jobs")
            assert jobs_res.status_code == 200
            assert len(jobs_res.json()["jobs"]) == 2

            # 4. Answer NEEDS_HUMAN_INPUT -> saves QAMemory & moves to OPEN
            ans_res = client.post(
                f"/api/jobs/{job_human.id}/answer",
                json={
                    "answers": {"q_notice": "2 weeks"},
                    "labels": {"q_notice": "Notice Period"},
                },
            )
            assert ans_res.status_code == 200
            assert ans_res.json()["status"] == JobStatus.OPEN.value

            session.expire_all()
            mem = session.scalars(
                select(QAMemory).where(
                    QAMemory.user_id == "default_user",
                    QAMemory.question_key == "notice period",
                )
            ).first()
            assert mem is not None and mem.answer == "2 weeks"

            # 5. Approve job_human (honest dry-run keeps OPEN) & Skip job_skip
            app_res = client.post(f"/api/jobs/{job_human.id}/approve")
            assert app_res.status_code == 200
            assert app_res.json()["status"] == JobStatus.OPEN.value
            assert app_res.json()["dry_run"] is True

            skip_res = client.post(f"/api/jobs/{job_skip.id}/skip")
            assert skip_res.status_code == 200
            assert skip_res.json()["status"] == JobStatus.SKIPPED_BY_USER.value

            # 6. Notifications mark-read
            notifs = client.get("/api/notifications?unread_only=true").json()["notifications"]
            assert len(notifs) == 1
            read_res = client.post(f"/api/notifications/{notifs[0]['id']}/read")
            assert read_res.status_code == 200
            assert read_res.json()["is_read"] is True

            # 7. Company blacklist
            bl_res = client.post(
                "/api/companies/blacklist",
                json={"name": "BadCo", "notes": "blacklist"},
            )
            assert bl_res.status_code == 200
            assert bl_res.json()["is_blacklisted"] is True
        finally:
            session.close()
