"""Tests for POST /api/system/health-check endpoint."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from src.core.models import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    RawJobPosting,
    SearchCriteria,
)
from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.llm.base import LLMError
from src.web.app import create_app, get_db_session, get_engine_dep, get_llm_dep

T = TypeVar("T", bound=BaseModel)


class _HealthyLLM:
    model = "gemini-3.5-flash"

    async def generate_text(
        self, prompt: str, *, system: str | None = None, temperature: float = 0.2
    ) -> str:
        return "OK"

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        raise NotImplementedError


class _FailingLLM:
    model = "gemini-3.5-flash"

    async def generate_text(
        self, prompt: str, *, system: str | None = None, temperature: float = 0.2
    ) -> str:
        raise LLMError("LLM_API_KEY is required for GeminiProvider.")

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        raise NotImplementedError


class _MockEngine:
    def __init__(self, status: EngineStatus) -> None:
        self._status = status
        self.closed = False

    async def health_check(self) -> EngineStatus:
        return self._status

    async def search_jobs(self, criteria: SearchCriteria) -> list[RawJobPosting]:
        return []

    async def inspect_apply_flow(self, job_url: str) -> ApplyFlowSpec:
        raise NotImplementedError

    async def submit_easy_apply(
        self, job_url: str, answers: FormAnswers
    ) -> ApplyResult:
        raise NotImplementedError

    async def close(self) -> None:
        self.closed = True


def _build_health_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    llm: object,
    engine: _MockEngine,
) -> TestClient:
    db_file = tmp_path / "health.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")

    db_engine = create_db_engine(db_url)
    Base.metadata.create_all(bind=db_engine)
    session_factory = get_session_factory(db_engine)

    app = create_app()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_llm_dep] = lambda: llm
    app.dependency_overrides[get_engine_dep] = lambda: engine
    return TestClient(app)


class TestSystemHealthCheck:
    """Verify POST /api/system/health-check healthy and degraded paths."""

    def test_health_check_all_healthy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_engine = _MockEngine(
            EngineStatus(
                healthy=True,
                authenticated=True,
                requires_login=False,
                requires_captcha=False,
                message="LinkedIn session is active.",
            )
        )
        with _build_health_client(
            tmp_path, monkeypatch, llm=_HealthyLLM(), engine=mock_engine
        ) as client:
            res = client.post("/api/system/health-check")

        assert res.status_code == 200
        data = res.json()
        assert data["db"]["ok"] is True
        assert data["llm"]["ok"] is True
        assert data["llm"]["model"] == "gemini-3.5-flash"
        assert data["linkedin"]["ok"] is True
        assert data["linkedin"]["authenticated"] is True
        assert mock_engine.closed is True

    def test_health_check_missing_llm_key_and_unauthenticated_linkedin(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_engine = _MockEngine(
            EngineStatus(
                healthy=True,
                authenticated=False,
                requires_login=True,
                requires_captcha=False,
                message="LinkedIn session is not authenticated.",
            )
        )
        with _build_health_client(
            tmp_path, monkeypatch, llm=_FailingLLM(), engine=mock_engine
        ) as client:
            res = client.post("/api/system/health-check")

        assert res.status_code == 200
        data = res.json()
        assert data["db"]["ok"] is True
        assert data["llm"]["ok"] is False
        assert "LLM_API_KEY" in data["llm"]["detail"]
        assert data["linkedin"]["authenticated"] is False
        assert data["linkedin"]["requires_login"] is True
        assert mock_engine.closed is True

    def test_individual_health_check_endpoints(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_engine = _MockEngine(
            EngineStatus(
                healthy=True,
                authenticated=True,
                requires_login=False,
                requires_captcha=False,
                message="LinkedIn session is active.",
            )
        )
        with _build_health_client(
            tmp_path, monkeypatch, llm=_HealthyLLM(), engine=mock_engine
        ) as client:
            db_res = client.post("/api/system/health-check/db")
            li_res = client.post("/api/system/health-check/linkedin")
            llm_res = client.post("/api/system/health-check/llm")

        assert db_res.status_code == 200
        assert db_res.json()["ok"] is True

        assert li_res.status_code == 200
        assert li_res.json()["ok"] is True
        assert li_res.json()["authenticated"] is True
        assert mock_engine.closed is True

        assert llm_res.status_code == 200
        assert llm_res.json()["ok"] is True
        assert llm_res.json()["model"] == "gemini-3.5-flash"
