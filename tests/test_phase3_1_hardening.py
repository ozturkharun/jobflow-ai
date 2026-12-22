"""Tests for Phase 3.1 security, safety, and resilience hardening."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from playwright.async_api import async_playwright
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db.base import Base
from src.db.models import CandidateProfile, Job, ScanRun
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine
from src.event_bus import EventBus
from src.llm.settings_store import (
    APIConnectionConfig,
    LLMRuntimeSettings,
    save_ai_runtime_settings,
)
from src.system_settings import load_system_runtime_settings
from src.web.app import create_app, get_db_session


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "hardening.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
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


def test_o4_walk_apply_steps_defaults_false():
    eng = LinkedInPlaywrightEngine()
    assert eng.walk_apply_steps is False


def test_o1_discard_never_clicks_submit_application():
    """English Easy Apply modal with 'Submit application' must NEVER be clicked by discard."""
    async def _run():
        eng = LinkedInPlaywrightEngine()
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(
                """
                <div role="dialog" style="display:block;">
                  <button id="submitBtn" onclick="window.__submitted = true">Submit application</button>
                  <button id="otherBtn" onclick="window.__other = true">Create alert</button>
                </div>
                """
            )
            clicked = await eng._click_discard_if_visible(page)
            assert clicked is False
            assert await page.evaluate("() => Boolean(window.__submitted)") is False
            assert await page.evaluate("() => Boolean(window.__other)") is False

            await page.set_content(
                """
                <div role="dialog" style="display:block;">
                  <button id="discardBtn" onclick="window.__discarded = true">Discard</button>
                </div>
                """
            )
            clicked2 = await eng._click_discard_if_visible(page)
            assert clicked2 is True
            assert await page.evaluate("() => Boolean(window.__discarded)") is True
            await browser.close()

    asyncio.run(_run())


def test_g2_settings_store_drops_key_when_base_url_or_provider_changes(tmp_path: Path):
    path = tmp_path / "llm.json"
    save_ai_runtime_settings(
        apis=[
            APIConnectionConfig(
                id="api-1",
                index=1,
                provider="openai",
                api_key="sk-secret-key",
                base_url="https://api.openai.com/v1",
            )
        ],
        features={},
        path=path,
    )
    # Same provider, DIFFERENT base_url, empty api_key -> MUST NOT reuse sk-secret-key
    saved = save_ai_runtime_settings(
        apis=[
            APIConnectionConfig(
                id="api-1",
                index=1,
                provider="openai",
                api_key="",
                base_url="https://evil.example.com/v1",
            )
        ],
        features={},
        path=path,
    )
    assert saved.apis[0].api_key == ""


def test_g9_reset_data_preserves_external_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, factory, engine = _make_app(tmp_path, monkeypatch)
    external_cv = tmp_path / "my_original_cv.pdf"
    external_cv.write_bytes(b"%PDF-1.4 original")
    managed_dir = tmp_path / "storage"
    managed_dir.mkdir(parents=True, exist_ok=True)
    managed_cv = managed_dir / "copy.pdf"
    managed_cv.write_bytes(b"%PDF-1.4 copy")

    try:
        with factory() as s:
            s.add(
                CandidateProfile(
                    user_id="default_user",
                    full_name="Test User",
                    raw_cv_path=str(external_cv),
                )
            )
            s.commit()

        with TestClient(app) as client:
            res = client.post("/api/system/reset-data")
            assert res.status_code == 200
        assert external_cv.exists(), "External CV file outside storage must NOT be deleted!"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_d2_startup_recovers_stale_running_scan_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, factory, engine = _make_app(tmp_path, monkeypatch)
    try:
        with factory() as s:
            run = ScanRun(user_id="default_user", source="linkedin", status="running")
            s.add(run)
            s.commit()
            run_id = run.id

        with TestClient(app):
            pass

        with factory() as s:
            refreshed = s.get(ScanRun, run_id)
            assert refreshed is not None
            assert refreshed.status == "failed"
            assert "restart" in (refreshed.error_message or "").lower()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_d4_corrupt_system_settings_returns_none(tmp_path: Path):
    path = tmp_path / "corrupt.json"
    path.write_text("{not valid json!!!", encoding="utf-8")
    assert load_system_runtime_settings(path) is None


def test_o1_apply_url_temporarily_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    app, _factory, engine = _make_app(tmp_path, monkeypatch)
    try:
        with TestClient(app) as client:
            res = client.post(
                "/api/jobs/apply-url",
                json={"url": "https://www.linkedin.com/jobs/view/123456/", "dry_run": True},
            )
            assert res.status_code == 404
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_p4_event_bus_queue_survives_timeout():
    bus = EventBus()

    async def _run():
        q = bus.open_queue("u1")
        try:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(q.get(), timeout=0.05)
            bus.publish("job_updated", {"job_id": 42}, user_id="u1")
            ev, data = await asyncio.wait_for(q.get(), timeout=0.5)
            assert ev == "job_updated"
            assert data["job_id"] == 42
        finally:
            bus.close_queue(q, "u1")

    asyncio.run(_run())
