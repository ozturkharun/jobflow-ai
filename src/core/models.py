"""Pydantic v2 domain models for job scanning and Easy Apply workflows."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class EngineStatus(BaseModel):
    """Health and authentication status of a job source engine."""

    healthy: bool
    authenticated: bool
    requires_login: bool = False
    requires_captcha: bool = False
    message: str = ""
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SearchCriteria(BaseModel):
    """Query parameters used to search for job postings."""

    keywords: str = Field(..., min_length=1)
    location: str = ""
    easy_apply_only: bool = False
    remote_only: bool = False
    experience_levels: list[str] = Field(default_factory=list)
    work_types: list[str] = Field(default_factory=list)
    job_types: list[str] = Field(default_factory=list)
    posted_within_days: int | None = Field(default=None, ge=1)
    sort_by: str = ""
    limit: int = Field(default=25, ge=1, le=100)
    exclude_external_ids: set[str] = Field(default_factory=set)


class RawJobPosting(BaseModel):
    """Normalized job posting scraped from a job source."""

    external_job_id: str = Field(..., min_length=1)
    source: str = "linkedin"
    title: str
    company: str
    company_url: str = ""
    company_logo_url: str = ""
    location: str = ""
    url: str
    is_easy_apply: bool = False
    description: str = ""
    posted_at: str | None = None
    salary_text: str | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class FormField(BaseModel):
    """Single input field discovered inside an application form step."""

    field_id: str
    label: str
    field_type: Literal[
        "text",
        "textarea",
        "select",
        "radio",
        "checkbox",
        "file",
        "number",
        "date",
        "unknown",
    ] = "text"
    required: bool = False
    options: list[str] = Field(default_factory=list)
    current_value: str | None = None
    step_index: int = Field(default=0, ge=0)


class ApplyFlowSpec(BaseModel):
    """Schema of an Easy Apply modal flow inspected without submitting."""

    job_url: str
    external_job_id: str = ""
    is_easy_apply: bool = True
    already_applied: bool = False
    total_steps: int = Field(default=1, ge=1)
    fields: list[FormField] = Field(default_factory=list)
    requires_resume_upload: bool = False
    notes: str = ""


class FormAnswers(BaseModel):
    """User/LLM-supplied answers for filling an application form."""

    job_url: str
    answers: dict[str, str | bool | list[str]] = Field(default_factory=dict)
    resume_source: Literal["linkedin_default", "linkedin_named", "app_cv"] = "linkedin_default"
    linkedin_resume_name: str | None = None
    resume_path: str | None = None
    dry_run: bool = True


class ApplyResult(BaseModel):
    """Outcome of attempting to submit (or dry-run) an application."""

    job_url: str
    external_job_id: str = ""
    status: Literal["submitted", "dry_run", "skipped", "failed", "blocked"]
    dry_run: bool = True
    message: str = ""
    submitted_at: datetime | None = None
