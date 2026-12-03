"""Tests for card-level search deduplication and pagination."""

from __future__ import annotations

from pathlib import Path
from typing import Any, TypeVar

import pytest
from pydantic import BaseModel
from sqlalchemy.orm import Session

from src.core.models import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    RawJobPosting,
    SearchCriteria,
)
from src.db.base import Base
from src.db.models import Job
from src.db.session import create_db_engine, get_session_factory
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine
from src.orchestrator import ScanOrchestrator
from src.resume.schemas import CanonicalResume
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile

T = TypeVar("T", bound=BaseModel)


class _FakeLLM:
    model = "fake-llm"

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
        return schema.model_validate(
            {
                "match_score": 80,
                "reasoning": "Good fit",
                "matched_skills": ["Python"],
                "missing_skills": [],
                "recommended_action": "apply",
            }
        )


class _CapturingEngine:
    def __init__(self) -> None:
        self.captured_criteria: SearchCriteria | None = None

    async def health_check(self) -> EngineStatus:
        return EngineStatus(healthy=True, authenticated=True, message="ok")

    async def search_jobs(self, criteria: SearchCriteria) -> list[RawJobPosting]:
        self.captured_criteria = criteria
        return []

    async def inspect_apply_flow(self, job_url: str) -> ApplyFlowSpec:
        raise NotImplementedError

    async def submit_easy_apply(
        self, job_url: str, answers: FormAnswers
    ) -> ApplyResult:
        raise NotImplementedError


class TestSearchDeduplication:
    """Verify SearchCriteria.exclude_external_ids, orchestrator isolation, and engine pagination."""

    def test_search_criteria_exclude_external_ids_defaults_and_coercion(self) -> None:
        c1 = SearchCriteria(keywords="Python")
        assert c1.exclude_external_ids == set()

        c2 = SearchCriteria(keywords="Python", exclude_external_ids=["101", "102", "101"])
        assert c2.exclude_external_ids == {"101", "102"}

    async def test_orchestrator_passes_only_matching_user_and_source_ids(
        self, tmp_path: Path
    ) -> None:
        db_file = tmp_path / "dedup_orch.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        engine = create_db_engine(db_url)
        Base.metadata.create_all(bind=engine)
        session: Session = get_session_factory(engine)()
        try:
            canonical = CanonicalResume(full_name="Ada", skills=["Python"])
            upsert_candidate_profile(session, canonical, user_id="user_1", is_confirmed=False)
            confirm_candidate_profile(session, user_id="user_1")

            session.add_all(
                [
                    Job(
                        user_id="user_1",
                        source="linkedin",
                        external_job_id="111",
                        title="J1",
                        url="https://linkedin.com/jobs/view/111/",
                    ),
                    Job(
                        user_id="user_1",
                        source="linkedin",
                        external_job_id="222",
                        title="J2",
                        url="https://linkedin.com/jobs/view/222/",
                    ),
                    Job(
                        user_id="user_2",
                        source="linkedin",
                        external_job_id="333",
                        title="Other user job",
                        url="https://linkedin.com/jobs/view/333/",
                    ),
                    Job(
                        user_id="user_1",
                        source="indeed",
                        external_job_id="444",
                        title="Other source job",
                        url="https://indeed.com/viewjob?jk=444",
                    ),
                ]
            )
            session.commit()

            fake_engine = _CapturingEngine()
            orch = ScanOrchestrator(
                session, fake_engine, _FakeLLM(), user_id="user_1"
            )
            await orch.run_scan(
                SearchCriteria(keywords="Python", exclude_external_ids={"555"})
            )

            assert fake_engine.captured_criteria is not None
            assert fake_engine.captured_criteria.exclude_external_ids == {
                "111",
                "222",
                "555",
            }
        finally:
            session.close()
            engine.dispose()

    async def test_engine_skips_excluded_ids_and_paginates_to_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        visited_urls: list[str] = []
        fetched_detail_urls: list[str] = []

        class _FakeMouse:
            async def wheel(self, dx: int, dy: int) -> None:
                return None

        class _FakeLocator:
            def __init__(self, count_val: int) -> None:
                self._count_val = count_val

            async def count(self) -> int:
                return self._count_val

        class _FakePage:
            url = "https://www.linkedin.com/jobs/search/"
            mouse = _FakeMouse()

            async def goto(self, url: str, **kwargs: Any) -> None:
                self.url = url
                visited_urls.append(url)

            async def wait_for_timeout(self, ms: int) -> None:
                return None

            async def wait_for_selector(self, sel: str, **kwargs: Any) -> None:
                return None

            def locator(self, sel: str) -> _FakeLocator:
                if "job-card-component-ref-" in sel:
                    return _FakeLocator(25)
                return _FakeLocator(0)

        engine = LinkedInPlaywrightEngine(fetch_descriptions=True)

        async def _fake_get_page() -> _FakePage:
            return _FakePage()

        async def _fake_detect_gate(page: Any) -> tuple[bool, bool]:
            return (False, False)

        # Page 0 returns 1 new job (after skipping excluded 101, 102);
        # Page 1 (start=25) returns 2 new jobs to reach limit=3.
        pages_cards = [
            [("101", "Old 1"), ("102", "Old 2"), ("201", "New 1")],
            [("202", "New 2"), ("203", "New 3")],
        ]

        async def _fake_parse_sdui(
            page: Any,
            limit: int,
            *,
            exclude_ids: set[str] | None = None,
            seen_ids: set[str] | None = None,
        ) -> list[RawJobPosting]:
            page_idx = 1 if "start=25" in page.url else 0
            excluded = exclude_ids or set()
            seen = seen_ids if seen_ids is not None else set()
            out: list[RawJobPosting] = []
            for jid, title in pages_cards[page_idx]:
                if len(out) >= limit:
                    break
                if jid in excluded or jid in seen:
                    continue
                seen.add(jid)
                out.append(
                    RawJobPosting(
                        external_job_id=jid,
                        title=title,
                        company="Acme",
                        url=f"https://www.linkedin.com/jobs/view/{jid}/",
                    )
                )
            return out

        async def _fake_fetch_details(url: str) -> tuple[str, bool]:
            fetched_detail_urls.append(url)
            return ("Full description", True)

        monkeypatch.setattr(engine, "_get_page", _fake_get_page)
        monkeypatch.setattr(engine, "_detect_gate", _fake_detect_gate)
        monkeypatch.setattr(engine, "_parse_sdui_cards", _fake_parse_sdui)
        monkeypatch.setattr(engine, "fetch_job_details", _fake_fetch_details)

        results = await engine.search_jobs(
            SearchCriteria(
                keywords="Python",
                limit=3,
                exclude_external_ids={"101", "102"},
            )
        )

        assert [r.external_job_id for r in results] == ["201", "202", "203"]
        assert len(visited_urls) == 2
        assert "start=25" in visited_urls[1]
        assert fetched_detail_urls == [
            "https://www.linkedin.com/jobs/view/201/",
            "https://www.linkedin.com/jobs/view/202/",
            "https://www.linkedin.com/jobs/view/203/",
        ]
