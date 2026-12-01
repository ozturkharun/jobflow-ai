"""Protocol contract that all job source browser/API engines must implement."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from src.core.models import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    RawJobPosting,
    SearchCriteria,
)


@runtime_checkable
class JobSourceEngine(Protocol):
    """Contract for searching jobs and inspecting/submitting applications."""

    async def health_check(self) -> EngineStatus:
        """Verify browser/session health and detect login or CAPTCHA gates."""
        ...

    async def search_jobs(self, criteria: SearchCriteria) -> list[RawJobPosting]:
        """Search for job postings matching the given criteria."""
        ...

    async def inspect_apply_flow(self, job_url: str) -> ApplyFlowSpec:
        """Open the application flow without submitting and extract form fields."""
        ...

    async def submit_easy_apply(
        self, job_url: str, answers: FormAnswers
    ) -> ApplyResult:
        """Fill and submit (or dry-run) an Easy Apply application."""
        ...
