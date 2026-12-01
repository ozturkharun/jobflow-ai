"""Tests for runtime LLM settings persistence and /api/settings/llm endpoints."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.llm.factory import get_llm_provider
from src.llm.providers import OpenAICompatibleProvider
from src.web.app import create_app, get_db_session


def _build_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "llm_settings.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    settings_file = tmp_path / "llm_settings.json"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(settings_file))
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
    monkeypatch.setenv("LLM_API_KEY", "AIzaSySecretKey1234567890abcd")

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


class TestLLMSettingsEndpoints:
    """Verify GET/PUT /api/settings/llm masking, persistence, and factory integration."""

    def test_get_masks_api_key_and_never_leaks_secret(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _build_client(tmp_path, monkeypatch) as client:
            res = client.get("/api/settings/llm")

        assert res.status_code == 200
        data = res.json()
        assert data["provider"] == "gemini"
        assert data["has_api_key"] is True
        assert data["api_key_masked"] != "AIzaSySecretKey1234567890abcd"
        assert "AIzaSySecretKey1234567890abcd" not in res.text
        assert data["api_key_masked"].startswith("AIza")
        assert data["api_key_masked"].endswith("abcd")

    def test_put_persists_preserves_key_and_updates_factory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        settings_path = tmp_path / "llm_settings.json"
        with _build_client(tmp_path, monkeypatch) as client:
            # 1. Save new key + provider
            put1 = client.put(
                "/api/settings/llm",
                json={
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "fallback_model": "",
                    "base_url": "",
                    "api_key": "sk-proj-TestSecretKey9988",
                },
            )
            assert put1.status_code == 200
            d1 = put1.json()
            assert d1["provider"] == "openai"
            assert d1["model"] == "gpt-4o-mini"
            assert d1["has_api_key"] is True
            assert "sk-proj-TestSecretKey9988" not in put1.text
            assert settings_path.exists()

            # 2. Update model with blank api_key -> preserves existing key
            put2 = client.put(
                "/api/settings/llm",
                json={
                    "provider": "openai",
                    "model": "gpt-4o",
                    "api_key": "",
                },
            )
            assert put2.status_code == 200
            d2 = put2.json()
            assert d2["model"] == "gpt-4o"
            assert d2["has_api_key"] is True
            assert d2["api_key_masked"].endswith("9988")

            # 3. GET /api/settings reflects effective provider & model
            sys_settings = client.get("/api/settings").json()
            assert sys_settings["llm_provider"] == "openai"
            assert sys_settings["llm_model"] == "gpt-4o"

        # 4. get_llm_provider() immediately uses updated runtime settings
        provider = get_llm_provider()
        assert isinstance(provider, OpenAICompatibleProvider)
        assert provider.model == "gpt-4o"
        assert provider.api_key == "sk-proj-TestSecretKey9988"
