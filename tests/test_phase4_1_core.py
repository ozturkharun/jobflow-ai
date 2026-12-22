"""Tests for Phase 4.1: structured AI job summary, daily apply limit enforcement, and system stats."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.base import Base, utcnow
from src.db.models import Application, Job, JobEvaluation
from src.matching.evaluator import EvaluationResult
from src.system_settings import SystemRuntimeSettings, save_system_runtime_settings
from src.web.app import create_app, get_db_session
from src.workflow.state_machine import JobStatus


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "p41.db"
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


def test_evaluation_result_coerces_nulls_and_keeps_summary():
    r = EvaluationResult(
        match_score=82,
        reasoning=None,
        role_summary=None,
        key_responsibilities=None,
        core_requirements=["Python"],
        nice_to_have=None,
    )
    assert r.reasoning == ""
    assert r.role_summary == ""
    assert r.key_responsibilities == []
    assert r.core_requirements == ["Python"]
    assert r.nice_to_have == []


def test_jobs_api_exposes_structured_summary_and_enforces_daily_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app, factory, engine = _make_app(tmp_path, monkeypatch)
    try:
        with factory() as s:
            j1 = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="s-1",
                title="Lead Analyst",
                company_name="Acme",
                url="https://example.com/s1",
                apply_type="easy_apply",
                status=JobStatus.OPEN.value,
            )
            j2 = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="s-2",
                title="Senior Engineer",
                company_name="Beta",
                url="https://example.com/s2",
                apply_type="easy_apply",
                status=JobStatus.OPEN.value,
            )
            s.add_all([j1, j2])
            s.flush()
            s.add(
                JobEvaluation(
                    job_id=j1.id,
                    score=90,
                    decision="match",
                    reasoning="Great fit",
                    details_json={
                        "role_summary": "Own growth analytics.",
                        "key_responsibilities": ["Build dashboards"],
                        "core_requirements": ["SQL", "Python"],
                        "nice_to_have": ["dbt"],
                    },
                )
            )
            s.add(
                Application(
                    user_id="default_user",
                    job_id=j2.id,
                    status="submitted",
                    dry_run=False,
                    submitted_at=utcnow(),
                )
            )
            s.commit()
            j1_id = j1.id

        save_system_runtime_settings(
            SystemRuntimeSettings(dry_run=False, daily_apply_limit=1)
        )
        with TestClient(app) as client:
            jobs = client.get("/api/jobs").json()["jobs"]
            j1_data = next(j for j in jobs if j["id"] == j1_id)
            assert j1_data["role_summary"] == "Own growth analytics."
            assert j1_data["key_responsibilities"] == ["Build dashboards"]
            assert j1_data["core_requirements"] == ["SQL", "Python"]
            assert j1_data["nice_to_have"] == ["dbt"]

            sys_res = client.get("/api/settings/system").json()
            assert sys_res["applied_today"] == 1
            assert sys_res["captcha_cooldown_seconds"] == 0

            # Daily limit reached (1/1) -> HTTP 429
            blocked = client.post(f"/api/jobs/{j1_id}/approve", json={})
            assert blocked.status_code == 429
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
