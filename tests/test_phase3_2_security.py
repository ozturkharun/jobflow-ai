"""Tests for Phase 3.2 security layer: JWT secret, setup, cookie auth, rate limit, G3/G8/G10/O8."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.auth.security import LoginRateLimiter, get_or_create_jwt_secret
from src.db.base import Base
from src.db.models import Company, Job
from src.resume.schemas import CanonicalResume
from src.resume.tailor import render_resume_pdf
from src.web.app import create_app, get_db_session


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "sec.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("BIND_HOST", "127.0.0.1")
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("STORAGE_LOCAL_DIR", str(tmp_path / "storage"))
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    app = create_app()

    def _override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db_session] = _override_db
    return app, factory, engine


def test_jwt_secret_never_uses_insecure_default():
    s1 = get_or_create_jwt_secret()
    s2 = get_or_create_jwt_secret()
    assert s1 == s2
    assert len(s1) >= 32
    assert s1 != "change-me-in-production"


def test_setup_password_migrates_default_user_and_closes_register(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app, factory, engine = _make_app(tmp_path, monkeypatch)
    try:
        with factory() as s:
            c = Company(user_id="default_user", name="LegacyCo")
            s.add(c)
            s.flush()
            s.add(
                Job(
                    user_id="default_user",
                    company_id=c.id,
                    source="linkedin",
                    external_job_id="leg-1",
                    title="Legacy Job",
                    company_name="LegacyCo",
                    url="https://example.com/1",
                )
            )
            s.commit()

        with TestClient(app) as client:
            h = client.get("/api/health").json()
            assert h["requires_setup"] is True

            res = client.post(
                "/api/auth/setup",
                json={"mode": "password", "email": "owner@local", "password": "StrongPassword123"},
            )
            assert res.status_code == 200
            assert "jobflow_session" in res.cookies
            owner_id = res.json()["user_id"]

            # Migrated legacy job is visible to owner via HttpOnly cookie
            jobs = client.get("/api/jobs")
            assert jobs.status_code == 200
            assert jobs.json()["count"] == 1

            # Second setup attempt is blocked
            res2 = client.post(
                "/api/auth/setup",
                json={"mode": "password", "email": "evil@local", "password": "AnotherPassword123"},
            )
            assert res2.status_code == 403

            # Open registration is closed after owner setup
            reg = client.post(
                "/api/auth/register",
                json={"email": "intruder@local", "password": "Password123", "full_name": "X"},
            )
            assert reg.status_code == 403

            # Logout clears cookie; subsequent unauthenticated access returns 401
            client.post("/api/auth/logout")
            assert client.get("/api/jobs").status_code == 401

        with factory() as s:
            job = s.query(Job).one()
            assert job.user_id == owner_id
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_login_rate_limiter_blocks_after_threshold():
    limiter = LoginRateLimiter(max_attempts=3, window_seconds=60)
    assert not limiter.is_blocked("ip:u")
    limiter.record_failure("ip:u")
    limiter.record_failure("ip:u")
    assert not limiter.is_blocked("ip:u")
    limiter.record_failure("ip:u")
    assert limiter.is_blocked("ip:u")
    limiter.clear("ip:u")
    assert not limiter.is_blocked("ip:u")


def test_g3_cross_origin_post_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, _factory, engine = _make_app(tmp_path, monkeypatch)
    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/system/reset-data",
                headers={"Origin": "https://evil.example.com", "Host": "127.0.0.1:8000"},
            )
            assert res.status_code == 403
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_g10_render_resume_pdf_escapes_xml_chars():
    canonical = CanonicalResume(
        full_name="Ada <script> & Co",
        email="ada@example.com",
        summary="Built A & B <systems> with <b>Python</b>",
        skills=["C++ & Rust", "SQL <3"],
    )
    pdf = render_resume_pdf(canonical)
    assert pdf.startswith(b"%PDF")
