"""Tests for multi-API (1..10) & per-feature AI configuration, web_search, and thinking_level."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.llm.factory import get_llm_provider
from src.llm.providers import GeminiProvider, OpenAICompatibleProvider
from src.web.app import create_app, get_db_session


class _DummyOut(BaseModel):
    decision: str
    score: int


def _build_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_file = tmp_path / "ai_prefs.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    settings_file = tmp_path / "ai_settings.json"

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(settings_file))
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
    monkeypatch.setenv("LLM_API_KEY", "AIzaLegacyEnvKey123456")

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


class TestMultiAPIAndPreferences:
    """Verify GET/PUT /api/settings/ai, 1..10 limit, key preservation, and task resolution."""

    def test_get_and_put_ai_settings_limits_and_key_preservation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _build_client(tmp_path, monkeypatch) as client:
            # 1. GET seeds API #1 and defaults company_qualifier.web_search to True
            get_res = client.get("/api/settings/ai")
            assert get_res.status_code == 200
            data = get_res.json()
            assert data["max_apis"] == 10
            assert len(data["apis"]) == 1
            assert data["features"]["company_qualifier"]["web_search"] is True
            assert data["features"]["job_matcher"]["web_search"] is False
            assert "AIzaLegacyEnvKey123456" not in get_res.text

            # 2. Reject 11 APIs
            eleven_apis = [
                {
                    "id": f"api_{i}",
                    "index": i,
                    "provider": "gemini",
                    "label": f"Key {i}",
                    "api_key": f"AIzaKey{i}",
                }
                for i in range(1, 12)
            ]
            too_many = client.put(
                "/api/settings/ai",
                json={"apis": eleven_apis, "features": {}},
            )
            assert too_many.status_code in (400, 422)

            # 3. Save 2 APIs (API #1 Gemini, API #2 OpenAI) + per-feature routing
            put_res = client.put(
                "/api/settings/ai",
                json={
                    "apis": [
                        {
                            "id": "api_1",
                            "index": 1,
                            "provider": "gemini",
                            "label": "Free",
                            "api_key": "AIzaFirstSecretKey9999",
                        },
                        {
                            "id": "api_2",
                            "index": 2,
                            "provider": "openai",
                            "label": "Paid",
                            "api_key": "sk-SecondSecretKey8888",
                        },
                    ],
                    "features": {
                        "company_qualifier": {
                            "api_id": "api_1",
                            "model": "gemini-3.8-flash",
                            "fallback_model": "gemini-flash-lite-latest",
                            "thinking_level": "medium",
                            "fallback_thinking_level": "low",
                            "web_search": True,
                        },
                        "job_matcher": {
                            "api_id": "api_2",
                            "model": "gpt-4o-mini",
                            "thinking_level": "low",
                            "web_search": False,
                        },
                    },
                },
            )
            assert put_res.status_code == 200
            assert "AIzaFirstSecretKey9999" not in put_res.text
            assert "sk-SecondSecretKey8888" not in put_res.text

            # 4. Re-save with blank api_key preserves existing keys
            put_blank = client.put(
                "/api/settings/ai",
                json={
                    "apis": [
                        {"id": "api_1", "index": 1, "provider": "gemini", "label": "Free", "api_key": ""},
                        {"id": "api_2", "index": 2, "provider": "openai", "label": "Paid", "api_key": ""},
                    ],
                    "features": put_res.json()["features"],
                },
            )
            assert put_blank.status_code == 200
            assert all(a["has_api_key"] for a in put_blank.json()["apis"])

        # 5. get_llm_provider(task=...) resolves each feature's API, model, thinking_level, web_search
        qual_llm = get_llm_provider(task="company_qualifier")
        assert isinstance(qual_llm, GeminiProvider)
        assert qual_llm.model == "gemini-3.8-flash"
        assert qual_llm.api_key == "AIzaFirstSecretKey9999"
        assert qual_llm.thinking_level == "medium"
        assert qual_llm.fallback_thinking_level == "low"
        assert qual_llm.web_search is True

        match_llm = get_llm_provider(task="match")
        assert isinstance(match_llm, OpenAICompatibleProvider)
        assert match_llm.model == "gpt-4o-mini"
        assert match_llm.api_key == "sk-SecondSecretKey8888"
        assert match_llm.thinking_level == "low"

    async def test_gemini_provider_sends_web_search_and_thinking_config(self) -> None:
        captured_payload: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured_payload.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": '```json\n{"decision": "whitelist", "score": 95}\n```'}]}}
                    ]
                },
            )

        provider = GeminiProvider(
            api_key="test-key",
            model="gemini-3.5-flash",
            thinking_level="medium",
            web_search=True,
            transport=httpx.MockTransport(handler),
        )
        res = await provider.generate_json("Evaluate Acme", _DummyOut)

        assert res == _DummyOut(decision="whitelist", score=95)
        assert captured_payload.get("tools") == [{"google_search": {}}]
        gen_cfg = captured_payload.get("generationConfig", {})
        assert isinstance(gen_cfg, dict)
        assert gen_cfg.get("thinkingConfig") == {"thinkingBudget": 4096}
        assert "responseMimeType" not in gen_cfg

    def test_scan_models_with_api_id_uses_selected_connection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, str] = {}

        async def _fake_list_models(
            provider: str, *, api_key: str = "", base_url: str = ""
        ) -> tuple[list[str], str]:
            captured["provider"] = provider
            captured["api_key"] = api_key
            return (["gpt-4o", "gpt-4o-mini"], "live")

        web_app_mod = importlib.import_module("src.web.app")
        monkeypatch.setattr(web_app_mod, "list_available_models", _fake_list_models)

        with _build_client(tmp_path, monkeypatch) as client:
            client.put(
                "/api/settings/ai",
                json={
                    "apis": [
                        {"id": "api_1", "index": 1, "provider": "gemini", "api_key": "AIzaKey1"},
                        {"id": "api_2", "index": 2, "provider": "openai", "api_key": "sk-OpenAI2"},
                    ],
                    "features": {},
                },
            )
            res = client.post("/api/settings/llm/models", json={"api_id": "api_2"})

        assert res.status_code == 200
        assert res.json()["ok"] is True
        assert captured["provider"] == "openai"
        assert captured["api_key"] == "sk-OpenAI2"

    async def test_gemini_provider_uses_fallback_thinking_level_on_503(self) -> None:
        payloads: list[tuple[str, dict[str, object]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url_str = str(request.url)
            body = json.loads(request.content.decode("utf-8"))
            payloads.append((url_str, body))
            if "gemini-3.5-flash:generateContent" in url_str:
                return httpx.Response(503, json={"error": {"message": "high demand"}})
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "fallback ok"}]}}]},
            )

        provider = GeminiProvider(
            api_key="test-key",
            model="gemini-3.5-flash",
            fallback_model="gemini-flash-lite-latest",
            thinking_level="high",
            fallback_thinking_level="low",
            retry_delay_seconds=0.0,
            transport=httpx.MockTransport(handler),
        )
        reply = await provider.generate_text("hello")
        assert reply == "fallback ok"
        assert len(payloads) == 3

        primary_cfg = payloads[0][1]["generationConfig"]
        fallback_cfg = payloads[2][1]["generationConfig"]
        assert isinstance(primary_cfg, dict) and isinstance(fallback_cfg, dict)
        assert primary_cfg["thinkingConfig"] == {"thinkingBudget": 8192}
        assert fallback_cfg["thinkingConfig"] == {"thinkingBudget": 1024}
