"""Tests for Phase 2 LLM providers, resume parsing, matching, form filling, orchestrator, and CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.apply.form_filler import FormFiller
from src.core.models import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    FormField,
    RawJobPosting,
    SearchCriteria,
)
from src.db.base import Base
from src.db.models import (
    CandidateProfile,
    Company,
    Job,
    JobEvaluation,
    Notification,
    ScanRun,
    StateTransition,
)
from src.db.session import create_db_engine, get_session_factory
from src.llm import (
    AnthropicProvider,
    GeminiProvider,
    LLMProvider,
    OpenAICompatibleProvider,
    get_llm_provider,
)
from src.matching.evaluator import EvaluationResult, JobEvaluator
from src.matching.pre_filter import PreFilterConfig, pre_filter_job
from src.orchestrator import ScanOrchestrator
from src.resume.parser import extract_resume_text, parse_resume_to_canonical
from src.resume.schemas import CanonicalResume
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.workflow.state_machine import JobStatus

T = TypeVar("T", bound=BaseModel)


class _SampleSchema(BaseModel):
    answer: str
    score: int


@pytest.fixture()
def db_session(tmp_path: Path) -> Session:
    """Create a fresh temporary SQLite database session."""
    db_file = tmp_path / "phase2_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(bind=engine)
    session = get_session_factory(engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


class TestLLMProvidersAndFactory:
    """Verify get_llm_provider factory and mocked httpx transports."""

    def test_factory_selects_providers_and_task_overrides(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "none.json"))
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
        monkeypatch.setenv("LLM_MATCH_MODEL", "gemini-flash-lite-latest")
        monkeypatch.setenv("LLM_API_KEY", "test-key")

        default_p = get_llm_provider()
        match_p = get_llm_provider("match")
        assert isinstance(default_p, GeminiProvider)
        assert isinstance(default_p, LLMProvider)
        assert default_p.model == "gemini-3.5-flash"
        assert match_p.model == "gemini-flash-lite-latest"

        ollama_p = get_llm_provider(provider="ollama")
        assert isinstance(ollama_p, OpenAICompatibleProvider)
        assert ollama_p.base_url == "http://localhost:11434/v1"

        anthropic_p = get_llm_provider(provider="anthropic", api_key="ant-key")
        assert isinstance(anthropic_p, AnthropicProvider)

        with pytest.raises(ValueError):
            get_llm_provider(provider="unknown_provider")

    async def test_gemini_generate_text_and_json(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            is_json = body.get("generationConfig", {}).get("responseMimeType") == "application/json"
            text = '{"answer": "ok", "score": 95}' if is_json else "hello gemini"
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": text}]}}]},
            )

        provider = GeminiProvider(
            api_key="test-key",
            transport=httpx.MockTransport(handler),
        )
        assert await provider.generate_text("hi") == "hello gemini"
        parsed = await provider.generate_json("hi", _SampleSchema)
        assert parsed == _SampleSchema(answer="ok", score=95)

    async def test_gemini_503_retries_and_falls_back_to_fallback_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url_str = str(request.url)
            calls.append(url_str)
            if "gemini-3.5-flash:generateContent" in url_str:
                return httpx.Response(503, json={"error": {"message": "high demand"}})
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": "fallback ok"}]}}]},
            )

        monkeypatch.setenv("JOBFLOW_LLM_SETTINGS_PATH", str(tmp_path / "none.json"))
        monkeypatch.setenv("LLM_PROVIDER", "gemini")
        monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
        monkeypatch.setenv("LLM_FALLBACK_MODEL", "gemini-flash-lite-latest")
        monkeypatch.setenv("LLM_API_KEY", "test-key")

        provider = get_llm_provider(transport=httpx.MockTransport(handler))
        assert isinstance(provider, GeminiProvider)
        provider.retry_delay_seconds = 0.0
        result = await provider.generate_text("hi")

        assert result == "fallback ok"
        assert len(calls) == 3
        assert "gemini-3.5-flash" in calls[0]
        assert "gemini-3.5-flash" in calls[1]
        assert "gemini-flash-lite-latest" in calls[2]

    async def test_openai_compatible_generate_text_and_json(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            is_json = body.get("response_format", {}).get("type") == "json_object"
            text = '{"answer": "openai", "score": 88}' if is_json else "hello openai"
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": text}}]},
            )

        provider = OpenAICompatibleProvider(
            api_key="test-key",
            transport=httpx.MockTransport(handler),
        )
        assert await provider.generate_text("hi") == "hello openai"
        parsed = await provider.generate_json("hi", _SampleSchema)
        assert parsed == _SampleSchema(answer="openai", score=88)

    async def test_anthropic_generate_text_and_json(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            prompt_text = body["messages"][0]["content"]
            is_json = "JSON" in prompt_text
            text = '{"answer": "claude", "score": 91}' if is_json else "hello claude"
            return httpx.Response(
                200,
                json={"content": [{"type": "text", "text": text}]},
            )

        provider = AnthropicProvider(
            api_key="test-key",
            transport=httpx.MockTransport(handler),
        )
        assert await provider.generate_text("hi") == "hello claude"
        parsed = await provider.generate_json("hi", _SampleSchema)
        assert parsed == _SampleSchema(answer="claude", score=91)


class _FakeLLM:
    """Deterministic in-memory LLMProvider for resume, matching, and form tests."""

    model = "fake-llm"

    def __init__(
        self,
        *,
        eval_scores: dict[str, int] | None = None,
        uncertain_fields: list[str] | None = None,
    ) -> None:
        self.eval_scores = eval_scores or {}
        self.uncertain_fields = uncertain_fields or []

    async def generate_text(
        self, prompt: str, *, system: str | None = None, temperature: float = 0.2
    ) -> str:
        return "ok"

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        if schema.__name__ == "CanonicalResume":
            return schema.model_validate(
                {
                    "full_name": "Ada Lovelace",
                    "email": "ada@example.com",
                    "phone": "+90 555 000 0000",
                    "location": "Istanbul",
                    "years_of_experience": 5,
                    "skills": ["Python", "FastAPI", "SQLAlchemy"],
                }
            )
        if schema.__name__ == "EvaluationResult":
            score = 85
            for key, val in self.eval_scores.items():
                if key in prompt:
                    score = val
                    break
            return schema.model_validate(
                {
                    "match_score": score,
                    "reasoning": "Good Python fit" if score >= 60 else "Low fit",
                    "matched_skills": ["Python"],
                    "missing_skills": [] if score >= 60 else ["Go"],
                    "recommended_action": "apply" if score >= 60 else "reject",
                }
            )
        # _LLMFieldAnswers
        return schema.model_validate(
            {
                "answers": {} if self.uncertain_fields else {"q_custom": "Yes, 5 years"},
                "uncertain_field_ids": self.uncertain_fields,
            }
        )


class _FakeEngine:
    """Mock JobSourceEngine returning deterministic postings and ApplyFlowSpecs."""

    def __init__(self, postings: list[RawJobPosting], flows: dict[str, ApplyFlowSpec]) -> None:
        self._postings = postings
        self._flows = flows

    async def health_check(self) -> EngineStatus:
        return EngineStatus(healthy=True, authenticated=True, message="ok")

    async def search_jobs(self, criteria: SearchCriteria) -> list[RawJobPosting]:
        return self._postings

    async def inspect_apply_flow(self, job_url: str) -> ApplyFlowSpec:
        return self._flows[job_url]

    async def submit_easy_apply(self, job_url: str, answers: FormAnswers) -> ApplyResult:
        return ApplyResult(
            job_url=job_url,
            status="dry_run",
            dry_run=True,
            message="Mock dry-run submit",
        )


class TestResumeAndMatchingPipeline:
    """Verify resume extraction/parsing/confirmation, pre_filter, evaluator, and form filler."""

    async def test_resume_extract_parse_and_confirm(
        self, tmp_path: Path, db_session: Session
    ) -> None:
        cv_file = tmp_path / "cv.txt"
        cv_file.write_text("Ada Lovelace\nSenior Python Developer\nada@example.com", encoding="utf-8")

        raw_text = extract_resume_text(cv_file)
        assert "Ada Lovelace" in raw_text

        with pytest.raises(FileNotFoundError):
            extract_resume_text(tmp_path / "missing.pdf")

        canonical = await parse_resume_to_canonical(raw_text, _FakeLLM())
        assert canonical.full_name == "Ada Lovelace"
        assert "Python" in canonical.skills

        profile = upsert_candidate_profile(
            db_session, canonical, raw_cv_path=str(cv_file), is_confirmed=False
        )
        assert profile.is_confirmed is False

        confirmed, resume_ver = confirm_candidate_profile(db_session)
        assert confirmed.is_confirmed is True
        assert resume_ver.is_tailored is False
        assert resume_ver.candidate_profile_id == confirmed.id

    def test_pre_filter_blocks_blacklisted_company_and_excluded_keyword(
        self, db_session: Session
    ) -> None:
        db_session.add(Company(user_id="default_user", name="SpamCorp", list_status="blacklist", is_blacklisted=True, notes="blacklist"))
        db_session.commit()

        cfg = PreFilterConfig(excluded_title_keywords=["Intern"])
        blocked_comp = RawJobPosting(
            external_job_id="1",
            title="Python Developer",
            company="SpamCorp",
            url="https://linkedin.com/jobs/view/1/",
            description="Great role",
        )
        res1 = pre_filter_job(blocked_comp, cfg, session=db_session)
        assert res1.passed is False
        assert any("Blacklisted" in r for r in res1.reasons)

        blocked_title = RawJobPosting(
            external_job_id="2",
            title="Software Intern",
            company="GoodCorp",
            url="https://linkedin.com/jobs/view/2/",
            description="Great role",
        )
        res2 = pre_filter_job(blocked_title, cfg, session=db_session)
        assert res2.passed is False

        good_job = RawJobPosting(
            external_job_id="3",
            title="Backend Python Engineer",
            company="GoodCorp",
            url="https://linkedin.com/jobs/view/3/",
            description="Build FastAPI services",
        )
        res3 = pre_filter_job(good_job, cfg, session=db_session)
        assert res3.passed is True

    async def test_form_filler_profile_and_human_input_flag(self) -> None:
        resume = CanonicalResume(
            full_name="Ada Lovelace",
            email="ada@example.com",
            phone="555-0100",
            years_of_experience=5,
        )
        spec = ApplyFlowSpec(
            job_url="https://linkedin.com/jobs/view/10/",
            fields=[
                FormField(field_id="f_email", label="Email", field_type="text", required=True),
                FormField(field_id="f_salary", label="Expected Salary", field_type="text", required=True),
            ],
        )
        filler = FormFiller(llm=_FakeLLM(uncertain_fields=["f_salary"]), dry_run=True)
        plan = await filler.fill_form(spec, resume)

        assert plan.answers.answers["f_email"] == "ada@example.com"
        assert plan.field_sources["f_email"] == "profile"
        assert plan.needs_human_input is True
        assert "Expected Salary" in plan.unanswered_fields


class TestScanOrchestratorEndToEnd:
    """Verify ScanOrchestrator end-to-end with mock engine and mock LLM."""

    async def test_orchestrator_semi_auto_flow(self, db_session: Session) -> None:
        canonical = CanonicalResume(
            full_name="Ada Lovelace",
            email="ada@example.com",
            skills=["Python", "FastAPI"],
        )
        upsert_candidate_profile(db_session, canonical, is_confirmed=False)
        confirm_candidate_profile(db_session)
        db_session.add(Company(user_id="default_user", name="BlockedCo", list_status="blacklist", is_blacklisted=True, notes="blacklist"))
        db_session.commit()

        postings = [
            RawJobPosting(
                external_job_id="101",
                title="Python FastAPI Engineer",
                company="GoodCo",
                url="https://linkedin.com/jobs/view/101/",
                is_easy_apply=True,
                description="Python FastAPI role",
            ),
            RawJobPosting(
                external_job_id="102",
                title="Go Rust Engineer",
                company="OtherCo",
                url="https://linkedin.com/jobs/view/102/",
                is_easy_apply=True,
                description="Go Rust role",
            ),
            RawJobPosting(
                external_job_id="103",
                title="External Python Role",
                company="ExtCo",
                url="https://linkedin.com/jobs/view/103/",
                is_easy_apply=False,
                description="External apply Python role",
            ),
            RawJobPosting(
                external_job_id="104",
                title="Python Role",
                company="BlockedCo",
                url="https://linkedin.com/jobs/view/104/",
                is_easy_apply=True,
                description="Should be pre-filtered",
            ),
        ]
        flows = {
            "https://linkedin.com/jobs/view/101/": ApplyFlowSpec(
                job_url="https://linkedin.com/jobs/view/101/",
                external_job_id="101",
                fields=[FormField(field_id="f_email", label="Email", required=True)],
            ),
        }
        engine = _FakeEngine(postings, flows)
        llm = _FakeLLM(eval_scores={"Go Rust": 25, "Python": 88})

        orch = ScanOrchestrator(
            db_session,
            engine,
            llm,
            mode="semi_auto",
            dry_run=True,
        )
        summary = await orch.run_scan(SearchCriteria(keywords="Python", limit=10))

        assert summary.healthy is True
        assert summary.jobs_found == 4
        assert summary.jobs_new == 4
        assert summary.pre_filtered_out == 1
        assert summary.evaluated_rejected == 1
        assert summary.awaiting_approval == 1
        assert summary.notified_external == 1

        # Re-running with same postings should skip all 4 as duplicates
        summary2 = await orch.run_scan(SearchCriteria(keywords="Python", limit=10))
        assert summary2.jobs_skipped_duplicate == 4
        assert summary2.jobs_new == 0

        jobs = {j.external_job_id: j for j in db_session.scalars(select(Job)).all()}
        assert jobs["101"].status == JobStatus.OPEN.value
        assert jobs["102"].status == JobStatus.OPEN.value
        assert jobs["103"].status == JobStatus.OPEN.value
        assert jobs["104"].status == JobStatus.OPEN.value

        evals_by_job = {e.job_id: e for e in db_session.scalars(select(JobEvaluation)).all()}
        assert evals_by_job[jobs["101"].id].decision == "match"
        assert evals_by_job[jobs["102"].id].decision == "low_match"
        assert evals_by_job[jobs["103"].id].decision == "match"
        assert evals_by_job[jobs["104"].id].decision == "filtered_out"

        assert len(db_session.scalars(select(ScanRun)).all()) == 2
        assert len(db_session.scalars(select(JobEvaluation)).all()) == 4
        assert len(db_session.scalars(select(Notification)).all()) == 1
        assert len(db_session.scalars(select(StateTransition)).all()) >= 4


class TestCLISmoke:
    """Smoke-test `python -m src.cli` subcommands."""

    def test_cli_help_db_init_and_list_pending(self, tmp_path: Path) -> None:
        help_res = subprocess.run(
            [sys.executable, "-m", "src.cli", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert help_res.returncode == 0
        assert "db-init" in help_res.stdout

        db_file = tmp_path / "cli_test.db"
        db_url = f"sqlite:///{db_file.as_posix()}"

        init_res = subprocess.run(
            [sys.executable, "-m", "src.cli", "--database-url", db_url, "db-init"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert init_res.returncode == 0
        assert '"status": "ok"' in init_res.stdout

        pending_res = subprocess.run(
            [sys.executable, "-m", "src.cli", "--database-url", db_url, "list-pending"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert pending_res.returncode == 0, pending_res.stderr
        assert json.loads(pending_res.stdout) == {"pending_count": 0, "jobs": []}
