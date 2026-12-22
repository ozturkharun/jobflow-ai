"""Tests for UX flow improvements: recovery, guards, coordinator, SSE, and unskip."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.browser_coordinator import BrowserCoordinator
from src.db.base import Base
from src.db.models import Company, Job, StateTransition
from src.event_bus import EventBus
from src.web.app import create_app, get_db_session
from src.workflow.state_machine import (
    JobStatus,
    can_auto_apply,
    recover_stale_applying_jobs,
)


def _make_session_factory(tmp_path):
    db_path = tmp_path / "ux_improvements.db"
    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False), engine


def test_recover_stale_applying_jobs(tmp_path):
    factory, engine = _make_session_factory(tmp_path)
    try:
        with factory() as session:
            stuck = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="stuck-1",
                title="Stuck Job",
                company_name="Acme",
                url="https://example.com/1",
                apply_type="easy_apply",
                status=JobStatus.APPLYING.value,
            )
            open_job = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="open-1",
                title="Open Job",
                company_name="Acme",
                url="https://example.com/2",
                apply_type="easy_apply",
                status=JobStatus.OPEN.value,
            )
            session.add_all([stuck, open_job])
            session.commit()

            recovered = recover_stale_applying_jobs(session, commit=True)
            assert recovered == [stuck.id]

            session.refresh(stuck)
            session.refresh(open_job)
            assert stuck.status == JobStatus.FAILED.value
            assert "server restart" in (stuck.metadata_json or {}).get("last_error", "")
            assert open_job.status == JobStatus.OPEN.value

            tr = session.query(StateTransition).filter_by(job_id=stuck.id).one()
            assert tr.from_status == JobStatus.APPLYING.value
            assert tr.to_status == JobStatus.FAILED.value
    finally:
        engine.dispose()


def test_can_auto_apply_guards():
    open_ok = SimpleNamespace(status="OPEN", match_score=85, apply_type="easy_apply")
    assert can_auto_apply(open_ok) == (True, "")

    discovered = SimpleNamespace(status="DISCOVERED", match_score=85, apply_type="easy_apply")
    ok, _ = can_auto_apply(discovered)
    assert not ok

    unscored = SimpleNamespace(status="OPEN", match_score=None, apply_type="easy_apply")
    ok, _ = can_auto_apply(unscored)
    assert not ok

    external = SimpleNamespace(status="OPEN", match_score=85, apply_type="external")
    ok, _ = can_auto_apply(external)
    assert not ok

    blacklisted = SimpleNamespace(list_status="blacklist")
    ok, reason = can_auto_apply(open_ok, blacklisted)
    assert not ok
    assert "blacklist" in reason.lower()


def test_event_bus_publish_subscribe_and_overflow():
    bus = EventBus(max_queue_size=2)

    async def _run():
        gen = bus.subscribe("user-a")
        first_task = asyncio.create_task(gen.__anext__())
        await asyncio.sleep(0)
        bus.publish("job_updated", {"id": 1}, user_id="user-a")
        bus.publish("job_updated", {"id": 2}, user_id="user-a")
        bus.publish("job_updated", {"id": 3}, user_id="user-a")
        ev1, data1 = await first_task
        assert ev1 == "job_updated"
        assert data1["id"] in {1, 2, 3}
        await gen.aclose()

    asyncio.run(_run())


def test_browser_coordinator_serializes_tasks():
    bus = EventBus()
    coord = BrowserCoordinator(bus=bus)
    order: list[str] = []

    async def _task(name: str, delay: float):
        order.append(f"start:{name}")
        status = coord.get_status()
        assert status["busy"] is True
        assert status["active"]["label"] == name
        await asyncio.sleep(delay)
        order.append(f"end:{name}")
        return name

    async def _run():
        r1, r2 = await asyncio.gather(
            coord.run_exclusive("scan", "t1", lambda: _task("t1", 0.03)),
            coord.run_exclusive("apply", "t2", lambda: _task("t2", 0.01)),
        )
        assert (r1, r2) == ("t1", "t2")
        assert order == ["start:t1", "end:t1", "start:t2", "end:t2"]
        assert coord.get_status()["busy"] is False

    asyncio.run(_run())


def test_unskip_last_error_browser_status_and_sse(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'api_ux.db'}")
    factory, engine = _make_session_factory(tmp_path)
    app = create_app()

    def _override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = _override_db

    try:
        with factory() as session:
            skipped = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="sk-1",
                title="Skipped Role",
                company_name="Beta",
                url="https://example.com/sk",
                apply_type="easy_apply",
                status=JobStatus.SKIPPED_BY_USER.value,
            )
            failed = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="fl-1",
                title="Failed Role",
                company_name="Beta",
                url="https://example.com/fl",
                apply_type="easy_apply",
                status=JobStatus.FAILED.value,
                metadata_json={"last_error": "Modal timeout"},
            )
            open_job = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="op-1",
                title="Open Role",
                company_name="Beta",
                url="https://example.com/op",
                apply_type="easy_apply",
                status=JobStatus.OPEN.value,
            )
            session.add_all([skipped, failed, open_job])
            session.commit()
            skipped_id, failed_id, open_id = skipped.id, failed.id, open_job.id

        with TestClient(app) as client:
            # Unskip works on SKIPPED_BY_USER
            res = client.post(f"/api/jobs/{skipped_id}/unskip")
            assert res.status_code == 200
            assert res.json()["status"] == JobStatus.OPEN.value

            # Unskip rejects non-skipped job
            res_409 = client.post(f"/api/jobs/{open_id}/unskip")
            assert res_409.status_code == 409

            # GET /api/jobs exposes last_error for FAILED jobs
            jobs_resp = client.get("/api/jobs")
            assert jobs_resp.status_code == 200
            jobs_by_id = {j["id"]: j for j in jobs_resp.json()["jobs"]}
            assert jobs_by_id[failed_id]["last_error"] == "Modal timeout"

            # Browser status endpoint
            b_resp = client.get("/api/browser/status")
            assert b_resp.status_code == 200
            assert set(b_resp.json().keys()) >= {"busy", "active", "queued_count", "queued"}

            # SSE once=true endpoint returns valid SSE framing
            sse_resp = client.get("/api/events?once=true")
            assert sse_resp.status_code == 200
            assert "text/event-stream" in sse_resp.headers["content-type"]
            assert "event: browser_status" in sse_resp.text
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
