"""Resilience tests for CV upload: null-tolerant schemas, LLM provider hardening, API errors."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from src.db.base import Base
from src.db.session import create_db_engine, get_session_factory
from src.llm.base import LLMError
from src.llm.providers import AnthropicProvider, GeminiProvider, OpenAICompatibleProvider
from src.resume.schemas import CanonicalResume, ExperienceEntry
from src.storage import LocalStorageBackend
from src.web.app import create_app, get_db_session, get_llm_dep, get_storage_dep

T = TypeVar("T", bound=BaseModel)


class _Sample(BaseModel):
    answer: str
    score: int


class TestCanonicalResumeNullCoercion:
    def test_llm_nulls_are_coerced(self) -> None:
        resume = CanonicalResume.model_validate(
            {
                "full_name": "Ada",
                "email": None,
                "phone": None,
                "location": None,
                "summary": None,
                "years_of_experience": "",
                "skills": ["Python", None],
                "highlights": None,
                "links": {"github": "https://gh", "x": None},
                "custom_qa": None,
                "experiences": [
                    {
                        "company": "Acme",
                        "end_date": None,
                        "is_current": None,
                        "highlights": None,
                        "description": None,
                    }
                ],
                "education": [{"institution": None, "degree": None}],
                "languages": [{"language": "EN", "proficiency": None}],
            }
        )
        assert resume.phone == "" and resume.location == "" and resume.email == ""
        assert resume.years_of_experience is None
        assert resume.skills == ["Python"]
        assert resume.links == {"github": "https://gh"}
        assert resume.custom_qa == {}
        exp = resume.experiences[0]
        assert exp.end_date == "" and exp.is_current is False and exp.highlights == []
        assert resume.education[0].institution == ""
        assert resume.languages[0].proficiency == ""

    def test_negative_years_becomes_none(self) -> None:
        assert CanonicalResume.model_validate({"years_of_experience": -3}).years_of_experience is None

    def test_experience_entry_nulls(self) -> None:
        e = ExperienceEntry.model_validate({"title": None, "highlights": [None, "x"]})
        assert e.title == "" and e.highlights == ["x"]


def _gemini_ok(parts: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": parts}}]})


class TestProviderResilience:
    async def test_gemini_skips_thought_parts(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return _gemini_ok(
                [
                    {"thought": True, "text": "thinking... {not json}"},
                    {"text": '{"answer": "real", "score": 7}'},
                ]
            )

        provider = GeminiProvider(api_key="k", transport=httpx.MockTransport(handler))
        assert await provider.generate_json("hi", _Sample) == _Sample(answer="real", score=7)

    async def test_gemini_retries_without_thinking_config_on_400(self) -> None:
        bodies: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            bodies.append(body)
            if "thinkingConfig" in body["generationConfig"]:
                return httpx.Response(
                    400, json={"error": {"message": "Thinking is not supported by this model"}}
                )
            return _gemini_ok([{"text": '{"answer": "ok", "score": 1}'}])

        provider = GeminiProvider(
            api_key="k", thinking_level="high", transport=httpx.MockTransport(handler)
        )
        assert await provider.generate_json("hi", _Sample) == _Sample(answer="ok", score=1)
        assert len(bodies) == 2
        assert "thinkingConfig" in bodies[0]["generationConfig"]
        assert "thinkingConfig" not in bodies[1]["generationConfig"]

    @pytest.mark.parametrize("exc", [httpx.ConnectError("boom"), httpx.ReadTimeout("slow")])
    @pytest.mark.parametrize("cls", [OpenAICompatibleProvider, AnthropicProvider])
    async def test_http_errors_wrapped_into_llm_error(self, cls: type, exc: Exception) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise exc

        provider = cls(api_key="k", transport=httpx.MockTransport(handler))
        with pytest.raises(LLMError):
            await provider.generate_text("hi")


class _FakeLLM:
    model = "fake"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def generate_text(self, prompt: str, *, system: str | None = None, temperature: float = 0.2) -> str:
        return "ok"

    async def generate_json(
        self, prompt: str, schema: type[T], *, system: str | None = None, temperature: float = 0.1
    ) -> T:
        if self.fail:
            raise LLMError("provider exploded")
        return schema.model_validate(
            {"full_name": "Grace Hopper", "email": "grace@example.com", "phone": None, "skills": ["Python", None]}
        )


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, llm: _FakeLLM) -> TestClient:
    db_url = f"sqlite:///{(tmp_path / 'cv.db').as_posix()}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("JOBFLOW_SYSTEM_SETTINGS_PATH", str(tmp_path / "sys.json"))
    monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "llm.json"))
    engine = create_db_engine(db_url)
    Base.metadata.create_all(bind=engine)
    factory = get_session_factory(engine)
    storage = LocalStorageBackend(tmp_path / "storage")
    app = create_app()

    def _db():
        s = factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db_session] = _db
    app.dependency_overrides[get_llm_dep] = lambda: llm
    app.dependency_overrides[get_storage_dep] = lambda: storage
    return TestClient(app)


class TestCVUploadEndpointErrors:
    def test_corrupt_pdf_returns_400_with_readable_detail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _client(tmp_path, monkeypatch, _FakeLLM()) as client:
            res = client.post(
                "/api/cv/upload", files={"file": ("bad.pdf", b"this is not a pdf", "application/pdf")}
            )
        assert res.status_code == 400, res.text
        assert isinstance(res.json()["detail"], str) and res.json()["detail"].strip()

    def test_llm_failure_returns_503_with_readable_detail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _client(tmp_path, monkeypatch, _FakeLLM(fail=True)) as client:
            res = client.post(
                "/api/cv/upload", files={"file": ("cv.txt", b"Grace Hopper\nPython", "text/plain")}
            )
        assert res.status_code == 503, res.text
        assert "provider exploded" in res.json()["detail"]

    def test_valid_txt_upload_with_null_llm_fields_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _client(tmp_path, monkeypatch, _FakeLLM()) as client:
            res = client.post(
                "/api/cv/upload", files={"file": ("cv.txt", b"Grace Hopper\nPython", "text/plain")}
            )
        assert res.status_code == 200, res.text
        assert res.json()["canonical_resume"]["full_name"] == "Grace Hopper"
        assert res.json()["canonical_resume"]["skills"] == ["Python"]
