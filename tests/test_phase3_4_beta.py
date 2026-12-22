"""Tests for Phase 3.4: doc-sync, pagination, rate guard, and CAPTCHA cooldown."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.apply.rate_guard import CaptchaCooldown, check_daily_apply_limit
from src.db.base import Base, utcnow
from src.db.models import Application, Job
from src.web.app import create_app, get_db_session
from src.workflow.state_machine import JobStatus


def test_doc_sync_ux_flows_contains_all_job_statuses():
    ux_path = Path("docs/UX_FLOWS.md")
    text = ux_path.read_text(encoding="utf-8")
    for status in JobStatus:
        assert status.value in text, f"Missing {status.value} in docs/UX_FLOWS.md!"


def test_jobs_pagination_returns_total_and_slice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_path = tmp_path / "pag.db"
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
    try:
        with factory() as s:
            for i in range(12):
                s.add(
                    Job(
                        user_id="default_user",
                        source="linkedin",
                        external_job_id=f"p-{i}",
                        title=f"Job {i}",
                        company_name="Acme",
                        url=f"https://example.com/{i}",
                    )
                )
            s.commit()

        with TestClient(app) as client:
            res = client.get("/api/jobs?limit=5&offset=5")
            assert res.status_code == 200
            body = res.json()
            assert body["total"] == 12
            assert body["count"] == 5
            assert body["limit"] == 5
            assert body["offset"] == 5
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_daily_apply_limit_and_captcha_cooldown(tmp_path: Path):
    db_path = tmp_path / "rg.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        with factory() as s:
            j = Job(
                user_id="u1",
                source="linkedin",
                external_job_id="rg-1",
                title="Role",
                company_name="Acme",
                url="https://example.com/rg",
            )
            s.add(j)
            s.flush()
            s.add(
                Application(
                    user_id="u1",
                    job_id=j.id,
                    status="submitted",
                    dry_run=False,
                    submitted_at=utcnow(),
                )
            )
            s.add(
                Application(
                    user_id="u1",
                    job_id=j.id,
                    status="dry_run",
                    dry_run=True,
                    submitted_at=utcnow(),
                )
            )
            s.commit()

            allowed, used, lim = check_daily_apply_limit(s, "u1", limit=1)
            assert not allowed
            assert used == 1
            assert lim == 1

            allowed2, _, _ = check_daily_apply_limit(s, "u1", limit=2)
            assert allowed2

        cd = CaptchaCooldown()
        assert cd.is_in_cooldown("u1") == (False, 0)
        cd.record_captcha("u1", minutes=10)
        active, remaining = cd.is_in_cooldown("u1")
        assert active is True
        assert remaining > 0
        cd.clear("u1")
        assert cd.is_in_cooldown("u1") == (False, 0)
    finally:
        engine.dispose()
