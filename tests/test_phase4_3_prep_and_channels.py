"""Tests for Phase 4.3: interview prep caching and Telegram/Discord notification adapters."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.apply.interview_prep import InterviewPrepBrief
from src.db.base import Base
from src.db.models import CandidateProfile, Job
from src.notifications.channels import DiscordWebhookChannel, TelegramNotificationChannel
from src.resume.schemas import CanonicalResume
from src.web.app import create_app, get_db_session, get_llm_dep


class _CountingPrepLLM:
    provider = "gemini"
    model = "gemini-3.5-flash"

    def __init__(self) -> None:
        self.calls = 0

    async def generate_json(self, prompt, schema, system="", temperature=0.0):
        self.calls += 1
        return InterviewPrepBrief(
            company_brief=f"Brief #{self.calls}",
            likely_questions=["Tell me about your SQL work."],
            talking_points=["Churn reduction"],
            questions_to_ask=["How is success measured?"],
        )


def test_interview_prep_caches_and_force_regenerates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_path = tmp_path / "p43.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    llm = _CountingPrepLLM()
    app = create_app()

    def _override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_llm_dep] = lambda: llm
    try:
        with factory() as s:
            s.add(
                CandidateProfile(
                    user_id="default_user",
                    full_name="Ada",
                    is_confirmed=True,
                    parsed_resume_json=CanonicalResume(full_name="Ada").model_dump(),
                )
            )
            j = Job(
                user_id="default_user",
                source="linkedin",
                external_job_id="ip-1",
                title="Data Lead",
                company_name="Acme",
                url="https://example.com/ip1",
            )
            s.add(j)
            s.commit()
            jid = j.id

        with TestClient(app) as client:
            r1 = client.post(f"/api/jobs/{jid}/interview-prep", json={"lang": "en"})
            assert r1.status_code == 200
            assert r1.json()["cached"] is False
            assert r1.json()["company_brief"] == "Brief #1"
            assert llm.calls == 1

            r2 = client.post(f"/api/jobs/{jid}/interview-prep", json={"lang": "en"})
            assert r2.status_code == 200
            assert r2.json()["cached"] is True
            assert llm.calls == 1

            r3 = client.post(f"/api/jobs/{jid}/interview-prep", json={"lang": "en", "force": True})
            assert r3.status_code == 200
            assert r3.json()["cached"] is False
            assert r3.json()["company_brief"] == "Brief #2"
            assert llm.calls == 2
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_telegram_and_discord_notification_channels():
    ok_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True}))
    fail_transport = httpx.MockTransport(lambda req: httpx.Response(500, text="err"))

    tg_ok = TelegramNotificationChannel("tok", "123", transport=ok_transport)
    assert tg_ok.send(user_id="u1", title="New Match", message="Score 92") is True

    tg_fail = TelegramNotificationChannel("tok", "123", transport=fail_transport)
    assert tg_fail.send(user_id="u1", title="New Match", message="Score 92") is False

    dc_ok = DiscordWebhookChannel("https://discord.example/hook", transport=ok_transport)
    assert dc_ok.send(user_id="u1", title="New Match", message="Score 92") is True

    dc_fail = DiscordWebhookChannel("https://discord.example/hook", transport=fail_transport)
    assert dc_fail.send(user_id="u1", title="New Match", message="Score 92") is False
