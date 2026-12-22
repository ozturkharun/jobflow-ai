"""Tests for live persistent System Runtime Settings (/api/settings/system)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sqlalchemy import select
from src.db.base import Base
from src.db.models import (
    Application,
    CandidateProfile,
    Company,
    CompanyPolicy,
    Job,
    JobEvaluation,
    Notification,
    QAMemory,
    ResumeVersion,
    ScanRun,
    SearchProfile,
    StateTransition,
    UserAccount,
)
from src.db.session import create_db_engine, get_session_factory
from src.system_settings import (
    SystemRuntimeSettings,
    load_system_runtime_settings,
    save_system_runtime_settings,
)
from src.web.app import create_app, get_db_session


def _build_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_url = f"sqlite:///{(tmp_path / 'sys.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "system_settings.json"))
    monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm_settings.json"))

    engine = create_db_engine(db_url)
    Base.metadata.create_all(bind=engine)
    session_factory = get_session_factory(engine)
    app = create_app()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db_session] = _override_db
    return TestClient(app)


PAYLOAD = {
    "dry_run": False,
    "application_mode": "semi_auto",
    "daily_apply_limit": 25,
    "active_hours_start": "09:30",
    "active_hours_end": "18:45",
    "scheduler_enabled": False,
    "scan_interval_minutes": 60,
}


class TestSystemRuntimeSettings:
    def test_module_save_and_load_roundtrip(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        assert load_system_runtime_settings(path) is None
        saved = save_system_runtime_settings(SystemRuntimeSettings(**PAYLOAD), path)
        assert saved.daily_apply_limit == 25
        loaded = load_system_runtime_settings(path)
        assert loaded is not None
        assert loaded.model_dump() == {**PAYLOAD, "security_mode": "unset"}
        assert json.loads(path.read_text(encoding="utf-8"))["application_mode"] == "semi_auto"

    def test_get_put_persist_and_health_reflects_live(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _build_client(tmp_path, monkeypatch) as client:
            res = client.get("/api/settings/system")
            assert res.status_code == 200
            assert res.json()["dry_run"] is True
            assert res.json()["application_mode"] == "semi_auto"

            rejected = client.put(
                "/api/settings/system", json={**PAYLOAD, "application_mode": "full_auto"}
            )
            assert rejected.status_code == 422

            res = client.put("/api/settings/system", json=PAYLOAD)
            assert res.status_code == 200, res.text
            for key, value in PAYLOAD.items():
                assert res.json()[key] == value

            res = client.get("/api/settings/system")
            for key, value in PAYLOAD.items():
                assert res.json()[key] == value

            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["dry_run"] is False

        persisted = json.loads((tmp_path / "system_settings.json").read_text(encoding="utf-8"))
        for key, value in PAYLOAD.items():
            assert persisted[key] == value

    @pytest.mark.parametrize(
        "override",
        [
            {"active_hours_start": "25:99"},
            {"active_hours_end": "7pm"},
            {"daily_apply_limit": 0},
            {"daily_apply_limit": 101},
            {"scan_interval_minutes": 14},
            {"scan_interval_minutes": 1441},
            {"application_mode": "yolo"},
        ],
    )
    def test_invalid_values_return_422_and_do_not_persist(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: dict
    ) -> None:
        with _build_client(tmp_path, monkeypatch) as client:
            res = client.put("/api/settings/system", json={**PAYLOAD, **override})
            assert res.status_code == 422, res.text
            assert client.get("/api/settings/system").json()["dry_run"] is True
        assert not (tmp_path / "system_settings.json").exists()

    def test_reset_data_deletes_user_operational_data_and_preserves_settings_and_other_users(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = f"sqlite:///{(tmp_path / 'reset.db').as_posix()}"
        sys_path = tmp_path / "system_settings.json"
        llm_path = tmp_path / "llm_settings.json"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")
        monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(sys_path))
        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(llm_path))
        monkeypatch.setenv("STORAGE_LOCAL_DIR", str(tmp_path))

        sys_path.write_text(json.dumps({"dry_run": False, "daily_apply_limit": 22}), encoding="utf-8")
        llm_path.write_text(json.dumps({"provider": "gemini", "model": "gemini-3.5-flash"}), encoding="utf-8")

        cv_file = tmp_path / "stored_cv.pdf"
        cv_file.write_bytes(b"%PDF-1.4 dummy")

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        factory = get_session_factory(engine)
        with factory() as s:
            comp = Company(user_id="default_user", name="Acme")
            other_comp = Company(user_id="other_user", name="OtherCo")
            s.add_all([comp, other_comp])
            s.flush()

            job = Job(
                user_id="default_user",
                company_id=comp.id,
                source="linkedin",
                external_job_id="1",
                title="Dev",
                company_name="Acme",
                url="https://linkedin.com/jobs/view/1/",
            )
            other_job = Job(
                user_id="other_user",
                company_id=other_comp.id,
                source="linkedin",
                external_job_id="2",
                title="OtherDev",
                company_name="OtherCo",
                url="https://linkedin.com/jobs/view/2/",
            )
            s.add_all([job, other_job])
            s.flush()

            prof = CandidateProfile(user_id="default_user", full_name="Ada", raw_cv_path=str(cv_file))
            sp = SearchProfile(user_id="default_user", name="Default", keywords="Python")
            s.add_all([prof, sp])
            s.flush()

            s.add_all(
                [
                    JobEvaluation(job_id=job.id, score=80, reasoning="ok", decision="match"),
                    StateTransition(user_id="default_user", job_id=job.id, from_status="DISCOVERED", to_status="OPEN"),
                    Application(user_id="default_user", job_id=job.id, status="DRY_RUN"),
                    Notification(user_id="default_user", job_id=job.id, channel="in_app", message="hi"),
                    ResumeVersion(user_id="default_user", candidate_profile_id=prof.id, name="Ada_CV", pdf_path=str(cv_file)),
                    ScanRun(user_id="default_user", search_profile_id=sp.id, status="completed"),
                    QAMemory(user_id="default_user", question_key="city", question_label="City", answer="Istanbul"),
                    CompanyPolicy(user_id="default_user", filter_mode="auto_qualify", whitelist_prompt="Product"),
                    UserAccount(user_id="default_user", email="ada@example.com", password_hash="hash"),
                ]
            )
            s.commit()

        app = create_app()

        def _db():
            s = factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _db
        with TestClient(app) as client:
            res = client.post("/api/system/reset-data")
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["status"] == "ok"
            d = body["deleted"]
            assert d["jobs"] == 1 and d["companies"] == 1 and d["applications"] == 1
            assert d["notifications"] == 1 and d["resume_versions"] == 1 and d["candidate_profiles"] == 1
            assert d["scan_runs"] == 1 and d["qa_memories"] == 1 and d["search_profiles"] == 1

        assert not cv_file.exists()
        assert sys_path.exists() and json.loads(sys_path.read_text(encoding="utf-8"))["daily_apply_limit"] == 22
        assert llm_path.exists() and json.loads(llm_path.read_text(encoding="utf-8"))["model"] == "gemini-3.5-flash"

        with factory() as s:
            for model in (Job, Company, Application, Notification, ResumeVersion, CandidateProfile, ScanRun, QAMemory, SearchProfile):
                assert s.scalars(select(model).where(model.user_id == "default_user")).all() == []
            assert s.scalars(select(JobEvaluation)).all() == []
            assert s.scalars(select(StateTransition)).all() == []
            # Preserved settings + other_user data
            pol = s.scalars(select(CompanyPolicy).where(CompanyPolicy.user_id == "default_user")).first()
            assert pol is not None and pol.whitelist_prompt == "Product"
            assert s.scalars(select(UserAccount).where(UserAccount.user_id == "default_user")).first() is not None
            assert len(s.scalars(select(Job).where(Job.user_id == "other_user")).all()) == 1
            assert len(s.scalars(select(Company).where(Company.user_id == "other_user")).all()) == 1
