"""Unit and contract tests for Phase 0 core models and LinkedInPlaywrightEngine."""

from __future__ import annotations

import inspect
from datetime import timezone
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import ValidationError

from src.core import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    FormField,
    JobSourceEngine,
    RawJobPosting,
    SearchCriteria,
)
from src.engines import LinkedInPlaywrightEngine
from src.engines.linkedin_playwright import _build_search_url, extract_job_id


class TestCoreModels:
    """Validate Pydantic v2 schemas, defaults, and constraints."""

    def test_engine_status_defaults_and_utc_timestamp(self) -> None:
        status = EngineStatus(healthy=True, authenticated=False)
        assert status.healthy is True
        assert status.authenticated is False
        assert status.requires_login is False
        assert status.requires_captcha is False
        assert status.message == ""
        assert status.checked_at.tzinfo == timezone.utc

    def test_search_criteria_validation(self) -> None:
        criteria = SearchCriteria(keywords="Python Developer", location="Remote")
        assert criteria.limit == 25
        assert criteria.easy_apply_only is False
        assert criteria.experience_levels == []

        with pytest.raises(ValidationError):
            SearchCriteria(keywords="")

        with pytest.raises(ValidationError):
            SearchCriteria(keywords="Python", posted_within_days=0)

        with pytest.raises(ValidationError):
            SearchCriteria(keywords="Python", limit=0)

        with pytest.raises(ValidationError):
            SearchCriteria(keywords="Python", limit=101)

    def test_raw_job_posting_validation(self) -> None:
        posting = RawJobPosting(
            external_job_id="123456",
            title="Backend Engineer",
            company="Acme Corp",
            url="https://www.linkedin.com/jobs/view/123456/",
        )
        assert posting.source == "linkedin"
        assert posting.is_easy_apply is False
        assert posting.raw_metadata == {}

        with pytest.raises(ValidationError):
            RawJobPosting(
                external_job_id="",
                title="Backend Engineer",
                company="Acme Corp",
                url="https://www.linkedin.com/jobs/view/123456/",
            )

    def test_form_field_validation(self) -> None:
        field = FormField(
            field_id="phone",
            label="Phone Number",
            field_type="text",
            required=True,
        )
        assert field.step_index == 0
        assert field.options == []

        with pytest.raises(ValidationError):
            FormField(field_id="x", label="X", field_type="invalid_type")  # type: ignore[arg-type]

        with pytest.raises(ValidationError):
            FormField(field_id="x", label="X", step_index=-1)

    def test_apply_flow_spec_validation(self) -> None:
        spec = ApplyFlowSpec(job_url="https://www.linkedin.com/jobs/view/123456/")
        assert spec.total_steps == 1
        assert spec.is_easy_apply is True
        assert spec.fields == []

        with pytest.raises(ValidationError):
            ApplyFlowSpec(
                job_url="https://www.linkedin.com/jobs/view/123456/",
                total_steps=0,
            )

    def test_form_answers_supports_mixed_answer_types(self) -> None:
        answers = FormAnswers(
            job_url="https://www.linkedin.com/jobs/view/123456/",
            answers={
                "phone": "555-0100",
                "authorized": True,
                "skills": ["Python", "Playwright"],
            },
        )
        assert answers.dry_run is True
        assert answers.resume_path is None

    def test_apply_result_status_literals(self) -> None:
        for valid_status in ("submitted", "dry_run", "skipped", "failed", "blocked"):
            res = ApplyResult(
                job_url="https://www.linkedin.com/jobs/view/123456/",
                status=valid_status,  # type: ignore[arg-type]
            )
            assert res.status == valid_status

        with pytest.raises(ValidationError):
            ApplyResult(
                job_url="https://www.linkedin.com/jobs/view/123456/",
                status="unknown_status",  # type: ignore[arg-type]
            )


class TestJobSourceEngineContract:
    """Verify LinkedInPlaywrightEngine conforms to JobSourceEngine."""

    def test_runtime_protocol_conformance(self) -> None:
        engine = LinkedInPlaywrightEngine(profile_dir="browser_profile")
        assert isinstance(engine, JobSourceEngine)

    @pytest.mark.parametrize(
        "method_name",
        ["health_check", "search_jobs", "inspect_apply_flow", "submit_easy_apply"],
    )
    def test_protocol_methods_are_async_and_signature_compatible(
        self, method_name: str
    ) -> None:
        proto_method = getattr(JobSourceEngine, method_name)
        impl_method = getattr(LinkedInPlaywrightEngine, method_name)

        assert inspect.iscoroutinefunction(proto_method)
        assert inspect.iscoroutinefunction(impl_method)

        proto_params = list(inspect.signature(proto_method).parameters.keys())
        impl_params = list(inspect.signature(impl_method).parameters.keys())
        assert impl_params == proto_params


class TestLinkedInEngineHelpersAndSafeguards:
    """Verify URL/ID helpers and Phase 0 dry-run safeguards without a live browser."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("urn:li:jobPosting:4492061521", "4492061521"),
            ("https://www.linkedin.com/jobs/view/python-dev-4451909310/", "4451909310"),
            ("https://www.linkedin.com/jobs/search/?currentJobId=4492789178", "4492789178"),
            ("https://www.linkedin.com/jobs/view/4492061521", "4492061521"),
            ("", ""),
            ("https://www.linkedin.com/feed/", ""),
        ],
    )
    def test_extract_job_id(self, raw: str, expected: str) -> None:
        assert extract_job_id(raw) == expected

    def test_build_search_url_encodes_filters(self) -> None:
        criteria = SearchCriteria(
            keywords="Python Engineer",
            location="United States",
            easy_apply_only=True,
            remote_only=True,
            posted_within_days=7,
            experience_levels=["entry", "mid_senior"],
        )
        url = _build_search_url(criteria)
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)

        assert parsed.netloc == "www.linkedin.com"
        assert parsed.path == "/jobs/search/"
        assert qs["keywords"] == ["Python Engineer"]
        assert qs["location"] == ["United States"]
        assert qs["f_AL"] == ["true"]
        assert qs["f_WT"] == ["2"]
        assert qs["f_TPR"] == [f"r{7 * 86400}"]
        assert qs["f_E"] == ["2,4"]

    async def test_submit_easy_apply_dry_run_safeguard(self) -> None:
        engine = LinkedInPlaywrightEngine(allow_live_submit=False)
        job_url = "https://www.linkedin.com/jobs/view/4492061521/"

        dry_res = await engine.submit_easy_apply(
            job_url, FormAnswers(job_url=job_url, dry_run=True)
        )
        assert dry_res.status == "dry_run"
        assert dry_res.dry_run is True
        assert dry_res.external_job_id == "4492061521"

        blocked_res = await engine.submit_easy_apply(
            job_url, FormAnswers(job_url=job_url, dry_run=False)
        )
        assert blocked_res.status == "blocked"
        assert blocked_res.dry_run is True
        assert blocked_res.external_job_id == "4492061521"

        live_flag_engine = LinkedInPlaywrightEngine(allow_live_submit=True)
        phase0_blocked = await live_flag_engine.submit_easy_apply(
            job_url, FormAnswers(job_url=job_url, dry_run=False)
        )
        assert phase0_blocked.status == "blocked"
        assert phase0_blocked.dry_run is True
