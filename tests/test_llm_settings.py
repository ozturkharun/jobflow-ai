"""Tests for runtime LLM settings persistence and /api/settings/llm endpoints."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.llm import list_available_models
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

    def test_other_provider_routes_to_openai_compatible(self) -> None:
        provider = get_llm_provider(
            provider="other",
            model="meta-llama/llama-3.1-8b",
            api_key="or-key",
            base_url="https://openrouter.ai/api/v1",
        )
        assert isinstance(provider, OpenAICompatibleProvider)
        assert provider.base_url == "https://openrouter.ai/api/v1"
        assert provider.model == "meta-llama/llama-3.1-8b"
        assert provider.api_key == "or-key"

    async def test_list_available_models_across_providers(self) -> None:
        def gemini_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.8-flash", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-4-argon", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.5-flash-tts", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.5-flash-image", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.5-flash-transcribe", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-pro", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-3.1-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/embedding-001", "supportedGenerationMethods": ["embedContent"]},
                    ]
                },
            )

        models_g, src_g = await list_available_models(
            "gemini", api_key="k", transport=httpx.MockTransport(gemini_handler)
        )
        assert src_g == "live"
        assert models_g == [
            "gemini-3.5-flash",
            "gemini-3.8-flash",
            "gemini-4-argon",
            "gemini-flash-latest",
        ]

        def openai_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]})

        models_o, src_o = await list_available_models(
            "other",
            api_key="k",
            base_url="https://custom.example/v1",
            transport=httpx.MockTransport(openai_handler),
        )
        assert src_o == "live"
        assert models_o == ["gpt-4o", "gpt-4o-mini"]

        def ollama_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"models": [{"name": "llama3.1:latest"}]})

        models_ol, src_ol = await list_available_models(
            "ollama", transport=httpx.MockTransport(ollama_handler)
        )
        assert src_ol == "live"
        assert models_ol == ["llama3.1:latest"]

        def anthropic_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"id": "claude-3-5-sonnet-latest"}]})

        models_a, src_a = await list_available_models(
            "anthropic", api_key="k", transport=httpx.MockTransport(anthropic_handler)
        )
        assert src_a == "live"
        assert models_a == ["claude-3-5-sonnet-latest"]

    def test_post_llm_models_endpoint_uses_saved_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, str] = {}

        async def _fake_list_models(
            provider: str, *, api_key: str = "", base_url: str = ""
        ) -> tuple[list[str], str]:
            captured["provider"] = provider
            captured["api_key"] = api_key
            captured["base_url"] = base_url
            return (["gemini-3.5-flash", "gemini-flash-lite-latest"], "live")

        import importlib

        web_app_mod = importlib.import_module("src.web.app")
        monkeypatch.setattr(web_app_mod, "list_available_models", _fake_list_models)

        with _build_client(tmp_path, monkeypatch) as client:
            client.put(
                "/api/settings/llm",
                json={
                    "provider": "other",
                    "model": "custom-model",
                    "base_url": "https://api.custom.dev/v1",
                    "api_key": "saved-secret-key",
                },
            )
            res = client.post("/api/settings/llm/models", json={})

        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["count"] == 2
        assert body["models"] == ["gemini-3.5-flash", "gemini-flash-lite-latest"]
        assert captured["provider"] == "other"
        assert captured["api_key"] == "saved-secret-key"
        assert captured["base_url"] == "https://api.custom.dev/v1"

    def test_post_llm_models_blocks_cross_provider_key_leak(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        called = False

        async def _fail_if_called(
            provider: str, *, api_key: str = "", base_url: str = ""
        ) -> tuple[list[str], str]:
            nonlocal called
            called = True
            return ([], "live")

        import importlib

        web_app_mod = importlib.import_module("src.web.app")
        monkeypatch.setattr(web_app_mod, "list_available_models", _fail_if_called)

        with _build_client(tmp_path, monkeypatch) as client:
            res = client.post("/api/settings/llm/models", json={"provider": "openai"})

        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is False
        assert body["models"] == []
        assert body["source"] == "error"
        assert "openai" in body["detail"].lower()
        assert "gemini" in body["detail"].lower()
        assert called is False
