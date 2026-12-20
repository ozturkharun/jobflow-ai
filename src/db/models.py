"""ORM models for job scanning, evaluation, application, and audit logging."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.db.base import Base, TimestampMixin, utcnow


class Company(TimestampMixin, Base):
    """Employer/company metadata."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(255), nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    logo_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_blacklisted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    is_whitelisted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    list_status: Mapped[str] = mapped_column(
        String(20), default="neutral", server_default="neutral"
    )
    enrichment_status: Mapped[str] = mapped_column(
        String(20), default="idle", server_default="idle"
    )
    company_profile_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    ai_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_confidence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ai_score_breakdown_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )

    jobs: Mapped[list[Job]] = relationship(back_populates="company")


class CandidateProfile(TimestampMixin, Base):
    """Candidate profile and parsed CV state."""

    __tablename__ = "candidate_profiles"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_candidate_profiles_user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    full_name: Mapped[str] = mapped_column(String(255), default="")
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_cv_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    parsed_resume_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    is_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)

    resume_versions: Mapped[list[ResumeVersion]] = relationship(
        back_populates="candidate_profile"
    )


class ResumeVersion(TimestampMixin, Base):
    """Base or job-tailored resume version."""

    __tablename__ = "resume_versions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    candidate_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="SET NULL"), nullable=True
    )
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL", name="fk_resume_versions_job_id"),
        nullable=True,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(255), default="default")
    is_tailored: Mapped[bool] = mapped_column(Boolean, default=False)
    content_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    pdf_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    candidate_profile: Mapped[CandidateProfile | None] = relationship(
        back_populates="resume_versions"
    )
    applications: Mapped[list[Application]] = relationship(
        back_populates="resume_version"
    )


class SearchProfile(TimestampMixin, Base):
    """Saved job search query and filter configuration."""

    __tablename__ = "search_profiles"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    name: Mapped[str] = mapped_column(String(255))
    keywords: Mapped[str] = mapped_column(String(500))
    location: Mapped[str] = mapped_column(String(255), default="")
    easy_apply_only: Mapped[bool] = mapped_column(Boolean, default=False)
    remote_only: Mapped[bool] = mapped_column(Boolean, default=False)
    filters_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    jobs: Mapped[list[Job]] = relationship(back_populates="search_profile")
    scan_runs: Mapped[list[ScanRun]] = relationship(back_populates="search_profile")


class Job(TimestampMixin, Base):
    """Discovered job posting tracked through the application workflow."""

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "source",
            "external_job_id",
            name="uq_jobs_user_source_external_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    company_id: Mapped[int | None] = mapped_column(
        ForeignKey("companies.id", ondelete="SET NULL"), nullable=True
    )
    search_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("search_profiles.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(64), default="linkedin")
    external_job_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(500))
    company_name: Mapped[str] = mapped_column(String(255), default="")
    location: Mapped[str] = mapped_column(String(255), default="")
    url: Mapped[str] = mapped_column(String(1000))
    apply_type: Mapped[str] = mapped_column(String(64), default="easy_apply")
    description: Mapped[str] = mapped_column(Text, default="")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(64), default="DISCOVERED", index=True)
    application_source: Mapped[str] = mapped_column(
        String(40), default="not_applied", server_default="not_applied"
    )

    company: Mapped[Company | None] = relationship(back_populates="jobs")
    search_profile: Mapped[SearchProfile | None] = relationship(back_populates="jobs")
    evaluations: Mapped[list[JobEvaluation]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    applications: Mapped[list[Application]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )
    notifications: Mapped[list[Notification]] = relationship(back_populates="job")
    state_transitions: Mapped[list[StateTransition]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class JobEvaluation(TimestampMixin, Base):
    """Pre-filter and LLM evaluation outcome for a job posting."""

    __tablename__ = "job_evaluations"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), index=True
    )
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    passed_prefilter: Mapped[bool] = mapped_column(Boolean, default=True)
    decision: Mapped[str] = mapped_column(String(64), default="pending")
    reasoning: Mapped[str] = mapped_column(Text, default="")
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    job: Mapped[Job] = relationship(back_populates="evaluations")


class Application(TimestampMixin, Base):
    """Application attempt and submitted/dry-run form snapshot."""

    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), index=True
    )
    resume_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("resume_versions.id", ondelete="SET NULL"), nullable=True
    )
    apply_channel: Mapped[str] = mapped_column(
        String(64), default="in_platform"
    )
    status: Mapped[str] = mapped_column(String(64), default="pending")
    form_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    job: Mapped[Job] = relationship(back_populates="applications")
    resume_version: Mapped[ResumeVersion | None] = relationship(
        back_populates="applications"
    )


class Notification(TimestampMixin, Base):
    """Outbound notification record for external-apply or human-input jobs."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    channel: Mapped[str] = mapped_column(String(64), default="console")
    title: Mapped[str] = mapped_column(String(255), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    is_sent: Mapped[bool] = mapped_column(Boolean, default=False)
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_read: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    job: Mapped[Job | None] = relationship(back_populates="notifications")


class ScanRun(Base):
    """Execution log for a scheduled or manual job search run."""

    __tablename__ = "scan_runs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    search_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("search_profiles.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(64), default="linkedin")
    status: Mapped[str] = mapped_column(String(64), default="running")
    jobs_found: Mapped[int] = mapped_column(Integer, default=0)
    jobs_new: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    search_profile: Mapped[SearchProfile | None] = relationship(
        back_populates="scan_runs"
    )


class StateTransition(Base):
    """Immutable audit log of job workflow state transitions."""

    __tablename__ = "state_transitions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), index=True
    )
    from_status: Mapped[str] = mapped_column(String(64))
    to_status: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")
    actor: Mapped[str] = mapped_column(String(64), default="system")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    job: Mapped[Job] = relationship(back_populates="state_transitions")


class UserAccount(TimestampMixin, Base):
    """Registered user account for local JWT or hosted SaaS auth."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(255), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    plan_tier: Mapped[str] = mapped_column(String(32), default="free")


class QAMemory(TimestampMixin, Base):
    """Self-learning Q&A memory for reusable form-field answers."""

    __tablename__ = "qa_memories"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "question_key",
            name="uq_qa_memories_user_question_key",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), default="default_user", index=True)
    question_key: Mapped[str] = mapped_column(String(255), index=True)
    question_label: Mapped[str] = mapped_column(String(500))
    answer: Mapped[str] = mapped_column(Text)
    usage_count: Mapped[int] = mapped_column(Integer, default=1)


class CompanyPolicy(Base):
    """Per-user company filtering mode and AI qualification prompts."""

    __tablename__ = "company_policies"
    __table_args__ = (
        UniqueConstraint("user_id", name="uq_company_policies_user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(
        String(64), default="default_user", index=True
    )
    filter_mode: Mapped[str] = mapped_column(String(32), default="blacklist_only")
    whitelist_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    blacklist_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    auto_add: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
