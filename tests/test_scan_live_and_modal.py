"""Tests for live scan telemetry, async scan trigger, modal dismissal, and noVNC/Fluxbox config."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, TypeVar

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright
from pydantic import BaseModel

from src.core.models import (
    ApplyFlowSpec,
    EngineStatus,
    RawJobPosting,
    SearchCriteria,
)
from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine
from src.resume.schemas import CanonicalResume
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.scan_tracker import ScanRunTracker, get_scan_tracker, load_run_events
from src.web.app import create_app, get_current_user, get_db_session, get_engine_dep, get_llm_dep

T = TypeVar("T", bound=BaseModel)


class TestScanRunTracker:
    def test_tracker_events_stall_detection_and_persistence(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("JOBFLOW_SCAN_LOG_DIR", str(tmp_path / "scan_logs"))
        tracker = ScanRunTracker()
        state = tracker.start_run("u1", run_id=42, step="Starting")
        assert tracker.is_running("u1") is True

        tracker.emit("u1", "info", "searching", "Searching LinkedIn", url="https://linkedin.com/jobs")
        tracker.emit("u1", "warn", "fetching_detail", "Slow page", job_title="Backend Dev")
        tracker.emit("u1", "stall", "inspecting_form", "Modal slow")
        tracker.emit("u1", "error", "inspecting_form", "Form error")

        # Simulate >20s dwell on same URL while running
        state.last_url_changed_at = state.last_url_changed_at - timedelta(seconds=25)
        live = tracker.get_live_dict("u1")
        assert live["status"] == "running"
        assert live["stall_warning"] is True
        assert live["page_dwell_seconds"] >= 25
        assert live["progress"]["warnings"] == 1
        assert live["progress"]["stalls"] == 1
        assert live["progress"]["errors"] == 1

        tracker.finish("u1", status="completed", message="Done")
        assert tracker.is_running("u1") is False

        persisted = load_run_events(42)
        assert persisted is not None
        assert persisted["status"] == "completed"
        assert len(persisted["events"]) >= 5


class _AsyncFakeEngine:
    def __init__(self) -> None:
        self._cb = None

    def set_progress_callback(self, cb) -> None:
        self._cb = cb

    async def health_check(self) -> EngineStatus:
        return EngineStatus(healthy=True, authenticated=True, message="ok")

    async def search_jobs(self, criteria: SearchCriteria) -> list[RawJobPosting]:
        if self._cb:
            self._cb("info", "searching", "Searching mock jobs", url="https://linkedin.com/jobs/search")
            self._cb("warn", "searching", "Minor warning")
        return [
            RawJobPosting(
                external_job_id="501",
                title="Python Engineer",
                company="Acme",
                location="Remote",
                url="https://linkedin.com/jobs/view/501/",
                apply_type="easy_apply",
            )
        ]

    async def fetch_job_details_with_company(self, job_url: str) -> tuple[RawJobPosting, dict[str, Any]]:
        return (
            RawJobPosting(
                external_job_id="501",
                title="Python Engineer",
                company="Acme",
                location="Remote",
                url=job_url,
                description="FastAPI Python",
                apply_type="easy_apply",
            ),
            {},
        )

    async def inspect_apply_flow(self, job_url: str) -> ApplyFlowSpec:
        return ApplyFlowSpec(job_url=job_url, apply_type="easy_apply")

    async def close(self) -> None:
        return None


class _AsyncFakeLLM:
    model = "fake-scan-llm"

    async def generate_text(self, prompt: str, *, system: str | None = None, temperature: float = 0.2) -> str:
        return "ok"

    async def generate_json(
        self, prompt: str, schema: type[T], *, system: str | None = None, temperature: float = 0.1
    ) -> T:
        return schema.model_validate({"match_score": 88, "reasoning": "Good match", "missing_skills": []})


class TestAsyncScanEndpoints:
    def test_async_trigger_live_events_and_user_isolation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_url = f"sqlite:///{(tmp_path / 'async_scan.db').as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("AUTH_MODE", "none")
        monkeypatch.setenv("DRY_RUN", "true")
        monkeypatch.setenv("JOBFLOW_SCAN_LOG_DIR", str(tmp_path / "scan_logs"))
        monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "sys.json"))
        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm.json"))

        # Clear shared tracker state for default_user
        get_scan_tracker()._states.clear()

        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        factory = get_session_factory(engine)
        with factory() as s:
            upsert_candidate_profile(
                s, CanonicalResume(full_name="Ada", email="ada@example.com", skills=["Python"]), is_confirmed=False
            )
            confirm_candidate_profile(s)

        active_user = {"id": "default_user"}
        app = create_app()

        def _db():
            s = factory()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db_session] = _db
        app.dependency_overrides[get_engine_dep] = lambda: _AsyncFakeEngine()
        app.dependency_overrides[get_llm_dep] = lambda: _AsyncFakeLLM()
        app.dependency_overrides[get_current_user] = lambda: active_user["id"]

        with TestClient(app) as client:
            trig = client.post("/api/scan/trigger", json={"keywords": "Python", "limit": 5, "async_mode": True})
            assert trig.status_code == 200, trig.text
            tjson = trig.json()
            assert tjson["status"] == "started" and tjson["async"] is True
            run_id = tjson["run_id"]

            # Wait for background task completion
            live = {}
            for _ in range(40):
                live = client.get("/api/scan/live").json()
                if live.get("status") == "completed":
                    break
                time.sleep(0.05)
            assert live.get("status") == "completed", live
            assert live["progress"]["found"] == 1
            assert any(e["level"] == "warn" for e in live["events"])
            run_id = run_id or live["run_id"]
            assert run_id is not None

            ev_res = client.get(f"/api/scan/runs/{run_id}/events")
            assert ev_res.status_code == 200, ev_res.text
            assert ev_res.json()["run_id"] == run_id

            # Different user gets 404
            active_user["id"] = "other_user"
            assert client.get(f"/api/scan/runs/{run_id}/events").status_code == 404


class TestModalDismissalAndContainerConfig:
    async def test_dismiss_modal_and_clear_blocking_dialogs_with_turkish_discard(self) -> None:
        html = """
        <!doctype html><html><body>
          <div id="applyModal" role="dialog" class="jobs-easy-apply-modal" style="display:block">
            <button aria-label="Dismiss" onclick="document.getElementById('discardModal').style.display='block'">X</button>
          </div>
          <div id="discardModal" role="dialog" style="display:none">
            <p>Başvuruyu kaydetmeden çıkmak istiyor musunuz?</p>
            <button onclick="document.getElementById('discardModal').style.display='none'; document.getElementById('applyModal').style.display='none';">
              Başvuruyu iptal et
            </button>
          </div>
        </body></html>
        """
        engine = LinkedInPlaywrightEngine()
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(html)

            modal = page.locator("#applyModal")
            await engine._dismiss_modal(page, modal)
            assert await page.locator("#applyModal").is_hidden()
            assert await page.locator("#discardModal").is_hidden()

            # Re-open both dialogs and verify _clear_blocking_dialogs clears them
            await page.evaluate(
                "document.getElementById('applyModal').style.display='block';"
                "document.getElementById('discardModal').style.display='block';"
            )
            cleared = await engine._clear_blocking_dialogs(page)
            assert cleared is True
            assert await page.locator("#applyModal").is_hidden()
            assert await page.locator("#discardModal").is_hidden()
            await browser.close()

    def test_entrypoint_and_dockerfile_novnc_viewport_config(self) -> None:
        root = Path(__file__).resolve().parent.parent
        entrypoint = (root / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
        dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")

        assert "/root/.fluxbox/apps" in entrypoint
        assert "[Position] (UPPERLEFT) {0 0}" in entrypoint
        assert "[Dimensions] {1280 800}" in entrypoint
        assert "/usr/share/novnc/index.html" in dockerfile
        assert "resize=scale&autoconnect=1" in dockerfile
