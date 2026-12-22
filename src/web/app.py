"""FastAPI Web Panel for JobFlow AI."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import threading
import time
from typing import Any, Generator, Literal
from urllib.parse import quote
import uuid

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.apply.interview_prep import generate_interview_prep
from src.apply.outreach import generate_outreach
from src.apply.qa_memory import save_qa_memory
from src.apply.rate_guard import count_todays_applied_jobs, get_captcha_cooldown
from src.apply.service import (
    DailyApplyLimitExceededError,
    cancel_assisted_submission,
    confirm_assisted_submission,
    prepare_or_submit_application,
)
from src.auth.dependencies import get_current_user
from src.auth.security import (
    LoginRateLimiter,
    SESSION_COOKIE_NAME,
    create_access_token,
    hash_password,
    verify_password,
)
from src.browser_coordinator import get_browser_coordinator
from src.companies.enricher import enrich_pending_companies
from src.companies.qualifier import (
    CompanyQualifier,
    _find_company_by_name,
    get_or_create_company,
    set_company_list_status,
)
from src.config import get_settings
from src.core.engine import JobSourceEngine

logger = logging.getLogger(__name__)
from src.core.models import FormAnswers, SearchCriteria
from src.core.text_utils import (
    detect_text_language,
    normalize_job_description,
    parse_posted_date,
)
from src.db.base import Base, utcnow
from src.db.models import (
    Application,
    CandidateProfile,
    Company,
    CompanyPolicy,
    Job,
    JobEvaluation,
    Notification,
    QAMemory,
    ResumeVersion,
    ScanRun,
    SearchProfile,
    StateTransition,
    UserAccount,
)
from src.db.session import create_db_engine, get_session_factory
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine, extract_job_id
from src.event_bus import get_event_bus
from src.i18n import get_supported_locales, load_locale, t
from src.linkedin_resumes import load_linkedin_resumes, save_linkedin_resumes
from src.llm.base import LLMError, LLMProvider
from src.llm.discovery import list_available_models
from src.llm.factory import get_llm_provider
from src.llm.usage import get_llm_usage_summary, record_llm_usage
from src.scan_tracker import get_scan_tracker, load_run_events
from src.llm.settings_store import (
    AI_FEATURE_PIPELINE_ORDER,
    AIFeatureConfig,
    APIConnectionConfig,
    DEFAULT_FEATURE_WEB_SEARCH,
    LLMRuntimeSettings,
    MAX_API_CONNECTIONS,
    THINKING_LEVELS,
    load_llm_runtime_settings,
    mask_api_key,
    save_ai_runtime_settings,
    save_llm_runtime_settings,
)
from src.matching.evaluator import JobEvaluator
from src.matching.pre_filter import PreFilterConfig, pre_filter_job
from src.orchestrator import ScanOrchestrator
from src.resume.parser import extract_resume_text, parse_resume_to_canonical
from src.resume.schemas import CanonicalResume
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.resume.tailor import tailor_resume_for_job
from src.resume.template_tailor import convert_docx_to_pdf_bytes
from src.scheduler import ScanScheduler
from src.storage import get_storage_backend
from src.storage.base import StorageBackend
from src.system_settings import (
    SystemRuntimeSettings,
    load_system_runtime_settings,
    save_system_runtime_settings,
)
from src.workflow.state_machine import (
    ApplicationSource,
    JobStatus,
    recover_stale_applying_jobs,
    transition_job_status,
)

_STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"
_DB_CACHE_LOCK = threading.Lock()
_DB_CACHE: dict[str, tuple[Engine, sessionmaker[Session]]] = {}


def _get_cached_session_factory(database_url: str) -> sessionmaker[Session]:
    """Return a cached sessionmaker for `database_url`, initializing schema once."""
    with _DB_CACHE_LOCK:
        cached = _DB_CACHE.get(database_url)
        if cached is not None:
            return cached[1]
        engine = create_db_engine(database_url)
        if database_url.startswith("sqlite"):
            with engine.begin() as conn:
                conn.execute(text("PRAGMA journal_mode=WAL"))
                conn.execute(text("PRAGMA busy_timeout=15000"))
        Base.metadata.create_all(bind=engine)
        factory = get_session_factory(engine)
        _DB_CACHE[database_url] = (engine, factory)
        return factory


def get_db_session() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session configured from AppSettings."""
    settings = get_settings()
    factory = _get_cached_session_factory(settings.database_url)
    session = factory()
    try:
        yield session
    finally:
        session.close()


def get_llm_dep() -> LLMProvider:
    """Resolve the default LLMProvider for web requests."""
    try:
        return get_llm_provider("form")
    except (LLMError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"LLM API anahtarı yapılandırılmamış veya ulaşılamıyor: {exc}",
        ) from exc


def get_storage_dep() -> StorageBackend:
    """Resolve the active StorageBackend."""
    return get_storage_backend()


def get_engine_dep() -> JobSourceEngine:
    """Resolve the default LinkedInPlaywrightEngine using runtime settings."""
    settings = get_settings()
    return LinkedInPlaywrightEngine(
        profile_dir=Path(settings.browser_profile_dir),
        headless=settings.headless,
        fetch_descriptions=True,
    )


def get_request_lang(request: Request) -> str:
    """Resolve UI/API response language: X-Lang -> ?lang= -> Accept-Language -> default_ui_lang."""
    settings = get_settings()
    supported = {item["code"] for item in get_supported_locales()}
    default_lang = settings.default_ui_lang if settings.default_ui_lang in supported else "en"

    candidates = [
        request.headers.get("X-Lang"),
        request.query_params.get("lang"),
    ]
    accept_lang = request.headers.get("Accept-Language") or ""
    if accept_lang:
        first_tag = accept_lang.split(",")[0].split(";")[0].strip()
        candidates.append(first_tag)

    for cand in candidates:
        if not cand:
            continue
        code = cand.strip().lower().split("-")[0]
        if code in supported:
            return code
    return default_lang


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=6)
    full_name: str = ""


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


class ConfirmCVRequest(BaseModel):
    overrides: dict[str, Any] | None = None


class RenameCVVersionRequest(BaseModel):
    name: str = Field(..., min_length=1)


class AnswerFieldsRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)


class BlacklistRequest(BaseModel):
    name: str = Field(..., min_length=1)
    notes: str = "blacklisted"


class CompanyUpdateRequest(BaseModel):
    list_status: Literal["neutral", "whitelist", "blacklist"] | None = None
    is_blacklisted: bool | None = None
    is_whitelisted: bool | None = None
    notes: str | None = None


class CompanyPolicyRequest(BaseModel):
    filter_mode: Literal["blacklist_only", "whitelist_only", "auto_qualify"] = (
        "blacklist_only"
    )
    whitelist_prompt: str | None = None
    blacklist_prompt: str | None = None
    auto_add: bool = False


class CompanyQualifyRequest(BaseModel):
    company_name: str = Field(..., min_length=1)
    context_text: str = ""


class LLMSettingsUpdateRequest(BaseModel):
    provider: Literal["gemini", "openai", "ollama", "anthropic", "other"]
    model: str = Field(..., min_length=1)
    fallback_model: str = ""
    base_url: str = ""
    api_key: str = ""


def _resolve_task_llm(request: Request, task: str) -> LLMProvider:
    """Resolve task-specific LLMProvider while honoring test dependency_overrides."""
    override_fn = request.app.dependency_overrides.get(get_llm_dep)
    if override_fn is not None:
        return override_fn()
    try:
        return get_llm_provider(task)
    except (LLMError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=t("backend.cv.llm_unavailable", get_request_lang(request), error=str(exc)),
        ) from exc


class LLMModelsRequest(BaseModel):
    provider: str = ""
    api_key: str = ""
    base_url: str = ""
    api_id: str = ""


class APIConnectionIn(BaseModel):
    id: str = ""
    index: int = Field(default=1, ge=1, le=MAX_API_CONNECTIONS)
    provider: Literal["gemini", "openai", "ollama", "anthropic", "other"] = "gemini"
    label: str = ""
    api_key: str = ""
    base_url: str = ""


class AIFeatureIn(BaseModel):
    api_id: str = ""
    model: str = ""
    fallback_model: str = ""
    thinking_level: Literal["default", "off", "low", "medium", "high"] = "default"
    fallback_thinking_level: Literal["default", "off", "low", "medium", "high"] = "default"
    web_search: bool = False
    settings: dict[str, Any] = Field(default_factory=dict)


class AISettingsUpdateRequest(BaseModel):
    apis: list[APIConnectionIn] = Field(..., min_length=1, max_length=MAX_API_CONNECTIONS)
    features: dict[str, AIFeatureIn] = Field(default_factory=dict)


def _effective_ai_settings_payload() -> dict[str, Any]:
    """Build masked multi-API & per-feature AI settings payload."""
    settings = get_settings()
    runtime = load_llm_runtime_settings()
    env_key = (os.getenv("LLM_API_KEY") or "").strip()
    env_base = (os.getenv("LLM_BASE_URL") or "").strip()

    if runtime and runtime.apis:
        raw_apis = list(runtime.apis)
    else:
        raw_apis = [
            APIConnectionConfig(
                id="api-1",
                index=1,
                provider=(runtime.provider if runtime and runtime.provider else settings.llm_provider).strip().lower(),
                label="",
                api_key=(runtime.api_key if runtime and runtime.api_key else env_key),
                base_url=(runtime.base_url if runtime and runtime.base_url else env_base),
            )
        ]

    api_items: list[dict[str, Any]] = []
    for idx, conn in enumerate(raw_apis, start=1):
        eff_key = conn.api_key.strip()
        if not eff_key and idx == 1 and env_key:
            eff_key = env_key
        norm_conn = APIConnectionConfig(
            id=conn.id or f"api-{idx}",
            index=idx,
            provider=conn.provider,
            label=conn.label,
            api_key="",
            base_url=conn.base_url,
        )
        api_items.append(
            {
                "id": norm_conn.id,
                "index": idx,
                "provider": norm_conn.provider,
                "label": norm_conn.label,
                "base_url": norm_conn.base_url,
                "has_api_key": bool(eff_key),
                "api_key_masked": mask_api_key(eff_key),
                "display_name": norm_conn.format_display_name(),
            }
        )

    default_api_id = api_items[0]["id"]
    default_model = (runtime.model if runtime and runtime.model else settings.llm_model).strip()
    default_fallback = (
        runtime.fallback_model if runtime and runtime.fallback_model else settings.llm_fallback_model
    ).strip()

    runtime_features = runtime.features if runtime else {}
    feature_items: dict[str, Any] = {}
    for feat_key in AI_FEATURE_PIPELINE_ORDER:
        if feat_key in runtime_features:
            f = runtime_features[feat_key]
            feature_items[feat_key] = {
                "api_id": f.api_id or default_api_id,
                "model": f.model or default_model,
                "fallback_model": f.fallback_model,
                "thinking_level": f.thinking_level if f.thinking_level in THINKING_LEVELS else "default",
                "fallback_thinking_level": (
                    f.fallback_thinking_level
                    if getattr(f, "fallback_thinking_level", "default") in THINKING_LEVELS
                    else "default"
                ),
                "web_search": bool(f.web_search),
                "settings": dict(f.settings or {}),
            }
        else:
            feature_items[feat_key] = {
                "api_id": default_api_id,
                "model": default_model,
                "fallback_model": default_fallback,
                "thinking_level": "default",
                "fallback_thinking_level": "default",
                "web_search": DEFAULT_FEATURE_WEB_SEARCH.get(feat_key, False),
                "settings": {},
            }

    return {
        "apis": api_items,
        "max_apis": MAX_API_CONNECTIONS,
        "feature_order": AI_FEATURE_PIPELINE_ORDER,
        "features": feature_items,
        "web_search_providers": {
            "gemini": "google_search",
            "openai": "web_search",
            "anthropic": "web_search",
        },
    }


def _effective_llm_summary() -> dict[str, Any]:
    """Return effective LLM settings with masked API key (never raw)."""
    settings = get_settings()
    runtime = load_llm_runtime_settings()

    provider = (runtime.provider if runtime and runtime.provider else settings.llm_provider).strip().lower()
    model = (runtime.model if runtime and runtime.model else settings.llm_model).strip()
    fallback_model = (
        runtime.fallback_model
        if runtime and runtime.fallback_model
        else settings.llm_fallback_model
    ).strip()
    base_url = (
        runtime.base_url
        if runtime and runtime.base_url
        else (os.getenv("LLM_BASE_URL") or "")
    ).strip()
    raw_key = (
        runtime.api_key
        if runtime and runtime.api_key
        else (os.getenv("LLM_API_KEY") or "")
    ).strip()

    return {
        "provider": provider,
        "model": model,
        "fallback_model": fallback_model,
        "base_url": base_url,
        "has_api_key": bool(raw_key),
        "api_key_masked": mask_api_key(raw_key),
    }


class ScanTriggerRequest(BaseModel):
    keywords: str = Field(..., min_length=1)
    location: str = ""
    limit: int = Field(default=10, ge=1, le=50)
    easy_apply_only: bool = False
    remote_only: bool = False
    work_types: list[str] = Field(default_factory=list)
    job_types: list[str] = Field(default_factory=list)
    posted_within_days: int | None = Field(default=None, ge=1)
    experience_levels: list[str] = Field(default_factory=list)
    sort_by: str = ""
    mode: str | None = None
    min_score: int = Field(default=60, ge=0, le=100)
    async_mode: bool = False


class SystemSettingsUpdateRequest(BaseModel):
    dry_run: bool = True
    application_mode: Literal["semi_auto", "full_auto"] = "semi_auto"
    daily_apply_limit: int = Field(default=15, ge=1, le=100)
    active_hours_start: str = "08:00"
    active_hours_end: str = "22:00"
    scheduler_enabled: bool = False
    scan_interval_minutes: int = Field(default=120, ge=15, le=1440)

    @field_validator("active_hours_start", "active_hours_end")
    @classmethod
    def _validate_hhmm(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", cleaned):
            raise ValueError("Time must be in HH:MM (00:00-23:59) format.")
        return cleaned


class ApproveJobRequest(BaseModel):
    resume_source: Literal["linkedin_default", "linkedin_named", "app_cv"] | None = None
    linkedin_resume_name: str | None = None
    resume_version_id: int | None = None


class ReevaluateJobRequest(BaseModel):
    scope: Literal["job", "company", "both"] = "both"
    min_score: int | None = Field(default=None, ge=0, le=100)


class ReevaluateBatchRequest(BaseModel):
    scope: Literal["job", "company", "both"] = "both"
    job_ids: list[int] | None = None
    min_score: int | None = Field(default=None, ge=0, le=100)


class TranslateJobRequest(BaseModel):
    target_lang: Literal["tr", "en"]
    force: bool = False


def _serialize_job(
    session: Session,
    job: Job,
    user_id: str,
    *,
    latest_eval: JobEvaluation | None = None,
    latest_app: Application | None = None,
    comp_obj: Company | None = None,
    failed_reason: str | None = None,
    _prefetched: bool = False,
) -> dict[str, Any]:
    """Serialize a Job row with latest evaluation, skills, description, and company."""
    if not _prefetched:
        latest_eval = session.scalars(
            select(JobEvaluation)
            .where(JobEvaluation.job_id == job.id)
            .order_by(JobEvaluation.id.desc())
        ).first()
        latest_app = session.scalars(
            select(Application)
            .where(Application.job_id == job.id)
            .order_by(Application.id.desc())
        ).first()
        comp_obj = (
            session.get(Company, job.company_id)
            if job.company_id is not None
            else _find_company_by_name(session, user_id, job.company_name or "")
        )
    display_status = (
        job.application_source
        if job.status == JobStatus.APPLIED.value
        else job.status
    )
    details = (
        latest_eval.details_json
        if latest_eval is not None and isinstance(latest_eval.details_json, dict)
        else {}
    )
    norm_desc = normalize_job_description(job.description)
    meta = job.metadata_json if isinstance(job.metadata_json, dict) else {}
    raw_translations = meta.get("translations") if isinstance(meta.get("translations"), dict) else {}
    cleaned_translations = {
        str(k): normalize_job_description(v)
        for k, v in raw_translations.items()
        if isinstance(v, str) and v.strip()
    }
    posted_date = meta.get("posted_date") if isinstance(meta.get("posted_date"), str) else None
    if not posted_date:
        raw_posted = meta.get("posted_at_raw") or meta.get("posted_at")
        if isinstance(raw_posted, str) and raw_posted.strip():
            posted_date = parse_posted_date(raw_posted, reference_dt=job.created_at)
    days_since_posted: int | None = None
    if posted_date:
        try:
            from datetime import date as _date

            days_since_posted = max(0, (utcnow().date() - _date.fromisoformat(posted_date)).days)
        except ValueError:
            posted_date = None
    last_error = meta.get("last_error") if isinstance(meta.get("last_error"), str) else None
    if not last_error and job.status == JobStatus.FAILED.value:
        if _prefetched:
            last_error = failed_reason
        else:
            failed_tr = session.scalars(
                select(StateTransition)
                .where(
                    StateTransition.job_id == job.id,
                    StateTransition.to_status == JobStatus.FAILED.value,
                )
                .order_by(StateTransition.id.desc())
            ).first()
            if failed_tr is not None and (failed_tr.reason or "").strip():
                last_error = failed_tr.reason.strip()
    return {
        "id": job.id,
        "external_job_id": job.external_job_id,
        "source": job.source,
        "title": job.title,
        "company_name": job.company_name,
        "location": job.location,
        "posted_date": posted_date,
        "days_since_posted": days_since_posted,
        "description": norm_desc,
        "description_lang": detect_text_language(norm_desc),
        "translations": cleaned_translations,
        "url": job.url,
        "apply_type": job.apply_type,
        "status": job.status,
        "application_source": job.application_source,
        "display_status": display_status,
        "last_error": last_error,
        "score": latest_eval.score if latest_eval else None,
        "passed_prefilter": bool(latest_eval.passed_prefilter) if latest_eval else True,
        "eval_decision": latest_eval.decision if latest_eval else None,
        "reasoning": latest_eval.reasoning if latest_eval else "",
        "matched_skills": list(details.get("matched_skills") or []),
        "missing_skills": list(details.get("missing_skills") or []),
        "recommended_action": details.get("recommended_action"),
        "role_summary": str(details.get("role_summary") or ""),
        "key_responsibilities": list(details.get("key_responsibilities") or []),
        "core_requirements": list(details.get("core_requirements") or []),
        "nice_to_have": list(details.get("nice_to_have") or []),
        "outreach": meta.get("outreach") if isinstance(meta.get("outreach"), dict) else {},
        "interview_prep": meta.get("interview_prep") if isinstance(meta.get("interview_prep"), dict) else {},
        "form_snapshot": latest_app.form_snapshot if latest_app else None,
        "company": (
            {
                "id": comp_obj.id,
                "name": comp_obj.name,
                "list_status": comp_obj.list_status,
                "enrichment_status": comp_obj.enrichment_status,
                "is_whitelisted": comp_obj.is_whitelisted,
                "is_blacklisted": comp_obj.is_blacklisted,
                "linkedin_url": comp_obj.linkedin_url,
                "logo_url": comp_obj.logo_url,
                "company_profile_json": comp_obj.company_profile_json,
                "notes": comp_obj.notes,
                "ai_score": comp_obj.ai_score,
                "ai_confidence": comp_obj.ai_confidence,
                "ai_score_breakdown_json": comp_obj.ai_score_breakdown_json,
            }
            if comp_obj is not None
            else None
        ),
    }


def _serialize_jobs_batch(
    session: Session, jobs: list[Job], user_id: str
) -> list[dict[str, Any]]:
    """Batch-serialize jobs in O(1) DB queries (eliminates N+1 in GET /api/jobs)."""
    if not jobs:
        return []
    job_ids = [j.id for j in jobs]

    eval_by_job: dict[int, JobEvaluation] = {}
    for ev in session.scalars(
        select(JobEvaluation)
        .where(JobEvaluation.job_id.in_(job_ids))
        .order_by(JobEvaluation.id.desc())
    ).all():
        if ev.job_id not in eval_by_job:
            eval_by_job[ev.job_id] = ev

    app_by_job: dict[int, Application] = {}
    for ap in session.scalars(
        select(Application)
        .where(Application.job_id.in_(job_ids))
        .order_by(Application.id.desc())
    ).all():
        if ap.job_id not in app_by_job:
            app_by_job[ap.job_id] = ap

    comp_by_id: dict[int, Company] = {}
    comp_by_name: dict[str, Company] = {}
    for comp in session.scalars(
        select(Company).where(Company.user_id == user_id)
    ).all():
        comp_by_id[comp.id] = comp
        if comp.name:
            comp_by_name[comp.name.strip().lower()] = comp

    failed_ids = [j.id for j in jobs if j.status == JobStatus.FAILED.value]
    failed_reason_by_job: dict[int, str] = {}
    if failed_ids:
        for tr in session.scalars(
            select(StateTransition)
            .where(
                StateTransition.job_id.in_(failed_ids),
                StateTransition.to_status == JobStatus.FAILED.value,
            )
            .order_by(StateTransition.id.desc())
        ).all():
            if tr.job_id not in failed_reason_by_job and (tr.reason or "").strip():
                failed_reason_by_job[tr.job_id] = tr.reason.strip()

    return [
        _serialize_job(
            session,
            job,
            user_id,
            latest_eval=eval_by_job.get(job.id),
            latest_app=app_by_job.get(job.id),
            comp_obj=(
                comp_by_id.get(job.company_id)
                if job.company_id is not None
                else comp_by_name.get((job.company_name or "").strip().lower())
            ),
            failed_reason=failed_reason_by_job.get(job.id),
            _prefetched=True,
        )
        for job in jobs
    ]


def _load_user_canonical_resume(session: Session, user_id: str) -> CanonicalResume:
    """Load the user's confirmed CanonicalResume (or latest parsed profile)."""
    profile = session.scalars(
        select(CandidateProfile)
        .where(
            CandidateProfile.user_id == user_id,
            CandidateProfile.is_confirmed.is_(True),
            CandidateProfile.parsed_resume_json.is_not(None),
        )
        .order_by(CandidateProfile.id.desc())
    ).first()
    if profile is None:
        profile = session.scalars(
            select(CandidateProfile)
            .where(
                CandidateProfile.user_id == user_id,
                CandidateProfile.parsed_resume_json.is_not(None),
            )
            .order_by(CandidateProfile.id.desc())
        ).first()
    if profile is None or not profile.parsed_resume_json:
        raise HTTPException(
            status_code=422,
            detail="No parsed CV found. Please upload and confirm a CV first.",
        )
    try:
        return CanonicalResume.model_validate(profile.parsed_resume_json)
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail=f"Saved CV profile is invalid: {exc}",
        ) from exc


class EnrichCompaniesRequest(BaseModel):
    company_ids: list[int] | None = None


class ApplyUrlRequest(BaseModel):
    url: str = Field(..., min_length=5)
    dry_run: bool = True


def _is_loopback_host(host: str) -> bool:
    h = (host or "").strip().lower()
    return h in {"", "127.0.0.1", "localhost", "::1"}


def _migrate_default_user_data(session: Session, new_user_id: str) -> None:
    """Transfer existing `default_user` records to the newly created owner account."""
    if not new_user_id or new_user_id == "default_user":
        return
    for model in (
        Job,
        Company,
        CandidateProfile,
        ResumeVersion,
        Application,
        Notification,
        StateTransition,
        ScanRun,
        QAMemory,
        CompanyPolicy,
        SearchProfile,
    ):
        if hasattr(model, "user_id"):
            rows = session.scalars(
                select(model).where(model.user_id == "default_user")
            ).all()
            for row in rows:
                row.user_id = new_user_id
    session.flush()


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
    )


class AuthSetupRequest(BaseModel):
    mode: Literal["password", "none"]
    email: str = "admin@local"
    password: str = ""


def create_app() -> FastAPI:
    """Create and configure the JobFlow AI FastAPI application."""
    login_limiter = LoginRateLimiter()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        settings = get_settings()
        try:
            factory = _get_cached_session_factory(settings.database_url)
            with factory() as startup_session:
                stale_enriching = startup_session.scalars(
                    select(Company).where(Company.enrichment_status == "enriching")
                ).all()
                for comp in stale_enriching:
                    comp.enrichment_status = (
                        "completed" if comp.company_profile_json else "failed"
                    )
                legacy_pending = startup_session.scalars(
                    select(Company).where(
                        Company.enrichment_status == "pending",
                        Company.linkedin_url.is_(None),
                    )
                ).all()
                for comp in legacy_pending:
                    comp.enrichment_status = (
                        "completed" if comp.company_profile_json else "idle"
                    )
                if stale_enriching or legacy_pending:
                    startup_session.commit()
                recovered_jobs = recover_stale_applying_jobs(startup_session, commit=True)
                if recovered_jobs:
                    logger.warning(
                        "Recovered %d stale APPLYING job(s) to FAILED: %s",
                        len(recovered_jobs),
                        recovered_jobs,
                    )
                stale_runs = startup_session.scalars(
                    select(ScanRun).where(ScanRun.status == "running")
                ).all()
                for run in stale_runs:
                    run.status = "failed"
                    run.finished_at = utcnow()
                    run.error_message = "Recovered stale running scan after server restart"
                if stale_runs:
                    startup_session.commit()
                    logger.warning("Recovered %d stale running ScanRun(s).", len(stale_runs))

                # Phase 3.2: INITIAL_ADMIN_PASSWORD bootstrap & non-loopback safety lock
                init_pw = (os.getenv("INITIAL_ADMIN_PASSWORD") or "").strip()
                existing_owner = startup_session.scalars(select(UserAccount)).first()
                runtime_sys = load_system_runtime_settings()
                if init_pw and existing_owner is None:
                    owner_id = f"user_{uuid.uuid4().hex[:12]}"
                    owner_email = (os.getenv("INITIAL_ADMIN_EMAIL") or "admin@local").strip().lower()
                    owner = UserAccount(
                        user_id=owner_id,
                        email=owner_email,
                        password_hash=hash_password(init_pw),
                        full_name="Owner",
                    )
                    startup_session.add(owner)
                    startup_session.flush()
                    _migrate_default_user_data(startup_session, owner_id)
                    startup_session.commit()
                    base_sys = runtime_sys or SystemRuntimeSettings()
                    base_sys.security_mode = "password"
                    save_system_runtime_settings(base_sys)
                    runtime_sys = base_sys
                    existing_owner = owner

                bind_host = (os.getenv("BIND_HOST") or "127.0.0.1").strip()
                allow_lan_no_auth = (
                    os.getenv("JOBFLOW_ALLOW_UNAUTHENTICATED_LAN") or ""
                ).strip().lower() in {"1", "true", "yes"}
                if (
                    not _is_loopback_host(bind_host)
                    and settings.auth_mode == "none"
                    and not allow_lan_no_auth
                    and existing_owner is None
                    and (runtime_sys is None or runtime_sys.security_mode != "password")
                ):
                    raise RuntimeError(
                        "Refusing to start on non-loopback BIND_HOST without password protection. "
                        "Set INITIAL_ADMIN_PASSWORD in .env or bind to 127.0.0.1."
                    )
        except RuntimeError:
            raise
        except Exception as exc:
            logger.warning("Startup recovery failed: %s", exc)
        scheduler: ScanScheduler | None = None
        if settings.scheduler_enabled:
            scheduler = ScanScheduler(settings)
            scheduler.start()
        _app.state.scheduler = scheduler
        try:
            yield
        finally:
            current_scheduler = getattr(_app.state, "scheduler", None)
            if current_scheduler is not None:
                current_scheduler.shutdown()
                _app.state.scheduler = None

    app = FastAPI(title="JobFlow AI Web Panel", version="0.3.5", lifespan=lifespan)

    @app.middleware("http")
    async def _origin_check_middleware(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                from urllib.parse import urlparse

                origin_host = (urlparse(origin).hostname or "").lower()
                req_host = (request.headers.get("host") or "").split(":")[0].strip().lower()
                allowed_env = {
                    h.strip().lower()
                    for h in (os.getenv("ALLOWED_HOSTS") or "").split(",")
                    if h.strip()
                }
                if origin_host and origin_host != req_host and origin_host not in allowed_env:
                    from fastapi.responses import JSONResponse

                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-origin request blocked."},
                    )
        return await call_next(request)

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        if _STATIC_INDEX.exists():
            return _STATIC_INDEX.read_text(encoding="utf-8")
        return "<h1>JobFlow AI Web Panel</h1>"

    @app.get("/api/health")
    async def health(session: Session = Depends(get_db_session)) -> dict[str, Any]:
        settings = get_settings()
        runtime_sys = load_system_runtime_settings()
        sec_mode = runtime_sys.security_mode if runtime_sys is not None else "unset"
        has_owner = session.scalars(select(UserAccount)).first() is not None
        requires_setup = (
            settings.auth_mode == "none" and sec_mode == "unset" and not has_owner
        )
        return {
            "status": "ok",
            "auth_mode": "local_jwt" if sec_mode == "password" else settings.auth_mode,
            "deployment_mode": settings.deployment_mode,
            "dry_run": settings.dry_run,
            "security_mode": sec_mode,
            "has_owner": has_owner,
            "requires_setup": requires_setup,
            "in_docker": (
                Path("/.dockerenv").exists()
                or os.getenv("JOBFLOW_IN_DOCKER", "").strip().lower() in {"1", "true", "yes"}
            ),
        }

    @app.get("/api/i18n/locales")
    async def i18n_locales() -> dict[str, Any]:
        settings = get_settings()
        return {
            "default": settings.default_ui_lang,
            "supported": get_supported_locales(),
        }

    @app.get("/api/i18n/{lang}")
    async def i18n_messages(lang: str) -> dict[str, Any]:
        settings = get_settings()
        supported = {item["code"] for item in get_supported_locales()}
        code = lang.strip().lower().split("-")[0]
        resolved = code if code in supported else settings.default_ui_lang
        return {"lang": resolved, "messages": load_locale(resolved)}

    async def _check_db_health(session: Session, lang: str = "en") -> dict[str, Any]:
        try:
            session.execute(text("SELECT 1"))
            return {"ok": True, "detail": t("backend.health.db_ok", lang)}
        except Exception as exc:
            return {"ok": False, "detail": t("backend.health.db_error", lang, error=str(exc))}

    async def _check_llm_health(request: Request, lang: str = "en") -> dict[str, Any]:
        eff = _effective_llm_summary()
        llm_res: dict[str, Any] = {
            "ok": False,
            "provider": eff["provider"],
            "model": eff["model"],
            "detail": "",
        }
        try:
            llm_provider_fn = request.app.dependency_overrides.get(get_llm_dep, get_llm_dep)
            llm = llm_provider_fn()
            llm_res["model"] = getattr(llm, "model", eff["model"])
            reply = await asyncio.wait_for(
                llm.generate_text(
                    "Reply with OK.",
                    system="Reply only OK.",
                    temperature=0.0,
                ),
                timeout=15.0,
            )
            llm_res["ok"] = True
            llm_res["detail"] = t("backend.health.llm_ok", lang, reply=reply.strip()[:80])
        except asyncio.TimeoutError:
            llm_res["detail"] = t("backend.health.llm_timeout", lang)
        except HTTPException as exc:
            llm_res["detail"] = str(exc.detail)
        except Exception as exc:
            llm_res["detail"] = t("backend.health.llm_error", lang, error=str(exc))
        return llm_res

    async def _check_linkedin_health(request: Request, lang: str = "en") -> dict[str, Any]:
        linkedin_res: dict[str, Any] = {
            "ok": False,
            "authenticated": False,
            "requires_login": False,
            "requires_captcha": False,
            "detail": "",
        }
        engine: Any = None
        async def _run_linkedin_check() -> dict[str, Any]:
            nonlocal engine
            try:
                engine_provider_fn = request.app.dependency_overrides.get(
                    get_engine_dep, get_engine_dep
                )
                engine = engine_provider_fn()
                status_obj = await engine.health_check()
                is_ok = bool(status_obj.healthy and status_obj.authenticated)
                if is_ok:
                    detail = t("backend.health.linkedin_ok", lang)
                    # Opportunistically sync LinkedIn CV names on first healthy check
                    try:
                        existing_li = load_linkedin_resumes(user_id="default_user")
                        if not existing_li.resumes and hasattr(engine, "fetch_linkedin_resumes"):
                            items = await engine.fetch_linkedin_resumes()
                            if items:
                                save_linkedin_resumes(items, user_id="default_user", merge=False)
                    except Exception:
                        pass
                elif status_obj.requires_captcha:
                    detail = t("backend.health.linkedin_captcha_required", lang)
                elif status_obj.requires_login:
                    detail = t("backend.health.linkedin_login_required", lang)
                else:
                    detail = status_obj.message
                return {
                    "ok": is_ok,
                    "authenticated": status_obj.authenticated,
                    "requires_login": status_obj.requires_login,
                    "requires_captcha": status_obj.requires_captcha,
                    "detail": detail,
                }
            except Exception as exc:
                return {
                    **linkedin_res,
                    "detail": t("backend.health.linkedin_error", lang, error=str(exc)),
                }
            finally:
                if engine is not None and hasattr(engine, "close"):
                    try:
                        await engine.close()
                    except Exception:
                        pass

        return await get_browser_coordinator().run_exclusive(
            "health_check",
            "LinkedIn health check",
            _run_linkedin_check,
        )

    @app.get("/api/browser/status")
    async def browser_status(
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        return get_browser_coordinator().get_status()

    @app.get("/api/events")
    async def sse_events(
        request: Request,
        once: bool = Query(default=False),
        user_id: str = Depends(get_current_user),
    ) -> StreamingResponse:
        async def _event_stream():
            init_payload = json.dumps(get_browser_coordinator().get_status())
            yield f"event: browser_status\ndata: {init_payload}\n\n"
            if once:
                return
            bus = get_event_bus()
            q = bus.open_queue(user_id)
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event_type, payload = await asyncio.wait_for(
                            q.get(), timeout=25.0
                        )
                        yield f"event: {event_type}\ndata: {json.dumps(payload, default=str)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": heartbeat\n\n"
            finally:
                bus.close_queue(q, user_id)

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    @app.post("/api/system/health-check/db")
    async def system_health_check_db(
        request: Request,
        _user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        return await _check_db_health(session, get_request_lang(request))

    @app.post("/api/system/health-check/linkedin")
    async def system_health_check_linkedin(
        request: Request,
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        return await _check_linkedin_health(request, get_request_lang(request))

    @app.post("/api/system/health-check/llm")
    async def system_health_check_llm(
        request: Request,
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        return await _check_llm_health(request, get_request_lang(request))

    @app.post("/api/system/health-check")
    async def system_health_check(
        request: Request,
        _user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        lang = get_request_lang(request)
        db_res = await _check_db_health(session, lang)
        linkedin_res = await _check_linkedin_health(request, lang)
        llm_res = await _check_llm_health(request, lang)
        return {"db": db_res, "llm": llm_res, "linkedin": linkedin_res}

    @app.get("/api/settings")
    async def read_settings(
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        settings = get_settings()
        eff_llm = _effective_llm_summary()
        return {
            "deployment_mode": settings.deployment_mode,
            "auth_mode": settings.auth_mode,
            "storage_backend": settings.storage_backend,
            "active_hours_start": settings.active_hours_start,
            "active_hours_end": settings.active_hours_end,
            "daily_apply_limit": settings.daily_apply_limit,
            "preferred_summary_lang": settings.preferred_summary_lang,
            "dry_run": settings.dry_run,
            "application_mode": settings.application_mode,
            "llm_provider": eff_llm["provider"],
            "llm_model": eff_llm["model"],
            "scheduler_enabled": settings.scheduler_enabled,
            "scan_interval_minutes": settings.scan_interval_minutes,
        }

    @app.get("/api/settings/system")
    async def get_system_settings_endpoint(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        settings = get_settings()
        _, cooldown_secs = get_captcha_cooldown().is_in_cooldown(user_id)
        return {
            "dry_run": settings.dry_run,
            "application_mode": settings.application_mode,
            "daily_apply_limit": settings.daily_apply_limit,
            "applied_today": count_todays_applied_jobs(session, user_id),
            "captcha_cooldown_seconds": cooldown_secs,
            "active_hours_start": settings.active_hours_start,
            "active_hours_end": settings.active_hours_end,
            "scheduler_enabled": settings.scheduler_enabled,
            "scan_interval_minutes": settings.scan_interval_minutes,
        }

    @app.put("/api/settings/system")
    async def update_system_settings_endpoint(
        payload: SystemSettingsUpdateRequest,
        request: Request,
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        if payload.application_mode == "full_auto":
            raise HTTPException(
                status_code=422,
                detail="Full-Auto mode is disabled until Assisted Apply and rate limiting are complete.",
            )
        saved = save_system_runtime_settings(
            SystemRuntimeSettings(
                dry_run=payload.dry_run,
                application_mode=payload.application_mode,
                daily_apply_limit=payload.daily_apply_limit,
                active_hours_start=payload.active_hours_start,
                active_hours_end=payload.active_hours_end,
                scheduler_enabled=payload.scheduler_enabled,
                scan_interval_minutes=payload.scan_interval_minutes,
            )
        )
        current_scheduler = getattr(request.app.state, "scheduler", None)
        if current_scheduler is not None:
            try:
                current_scheduler.shutdown()
            except Exception:
                pass
            request.app.state.scheduler = None
        if saved.scheduler_enabled and get_engine_dep not in request.app.dependency_overrides:
            new_scheduler = ScanScheduler(get_settings())
            new_scheduler.start()
            request.app.state.scheduler = new_scheduler
        return saved.model_dump(mode="json")

    @app.post("/api/system/reset-data")
    async def reset_user_data_endpoint(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        """Delete all scanned jobs, companies, CVs, applications, notifications, and Q&A memory for `user_id` while preserving settings."""
        file_paths: list[str] = []
        for rv in session.scalars(
            select(ResumeVersion).where(ResumeVersion.user_id == user_id)
        ).all():
            if rv.pdf_path:
                file_paths.append(rv.pdf_path)
            if rv.source_file_path:
                file_paths.append(rv.source_file_path)
        for cp in session.scalars(
            select(CandidateProfile).where(CandidateProfile.user_id == user_id)
        ).all():
            if cp.raw_cv_path:
                file_paths.append(cp.raw_cv_path)

        storage_root = Path(get_settings().storage_local_dir).resolve()
        for fp in file_paths:
            try:
                candidate = Path(fp).resolve()
                if candidate.is_relative_to(storage_root):
                    candidate.unlink(missing_ok=True)
            except Exception:
                pass

        job_ids = list(
            session.scalars(select(Job.id).where(Job.user_id == user_id)).all()
        )

        if job_ids:
            session.execute(
                delete(StateTransition).where(
                    or_(
                        StateTransition.job_id.in_(job_ids),
                        StateTransition.user_id == user_id,
                    )
                )
            )
            session.execute(
                delete(JobEvaluation).where(
                    or_(
                        JobEvaluation.job_id.in_(job_ids),
                        JobEvaluation.user_id == user_id,
                    )
                )
            )
            app_res = session.execute(
                delete(Application).where(
                    or_(
                        Application.user_id == user_id,
                        Application.job_id.in_(job_ids),
                    )
                )
            )
        else:
            session.execute(
                delete(StateTransition).where(StateTransition.user_id == user_id)
            )
            session.execute(
                delete(JobEvaluation).where(JobEvaluation.user_id == user_id)
            )
            app_res = session.execute(
                delete(Application).where(Application.user_id == user_id)
            )

        notif_res = session.execute(
            delete(Notification).where(Notification.user_id == user_id)
        )
        rv_res = session.execute(
            delete(ResumeVersion).where(ResumeVersion.user_id == user_id)
        )
        cp_res = session.execute(
            delete(CandidateProfile).where(CandidateProfile.user_id == user_id)
        )
        job_res = session.execute(delete(Job).where(Job.user_id == user_id))
        comp_res = session.execute(delete(Company).where(Company.user_id == user_id))
        scan_res = session.execute(delete(ScanRun).where(ScanRun.user_id == user_id))
        qa_res = session.execute(delete(QAMemory).where(QAMemory.user_id == user_id))
        sp_res = session.execute(
            delete(SearchProfile).where(SearchProfile.user_id == user_id)
        )
        session.commit()

        return {
            "status": "ok",
            "deleted": {
                "jobs": int(job_res.rowcount or 0),
                "companies": int(comp_res.rowcount or 0),
                "applications": int(app_res.rowcount or 0),
                "notifications": int(notif_res.rowcount or 0),
                "resume_versions": int(rv_res.rowcount or 0),
                "candidate_profiles": int(cp_res.rowcount or 0),
                "scan_runs": int(scan_res.rowcount or 0),
                "qa_memories": int(qa_res.rowcount or 0),
                "search_profiles": int(sp_res.rowcount or 0),
            },
        }

    @app.get("/api/settings/llm")
    async def get_llm_settings_endpoint(
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        return _effective_llm_summary()

    @app.put("/api/settings/llm")
    async def update_llm_settings_endpoint(
        payload: LLMSettingsUpdateRequest,
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        save_llm_runtime_settings(
            LLMRuntimeSettings(
                provider=payload.provider,
                model=payload.model,
                fallback_model=payload.fallback_model,
                base_url=payload.base_url,
                api_key=payload.api_key,
            ),
            preserve_existing_key=True,
        )
        return _effective_llm_summary()

    @app.get("/api/settings/ai")
    async def get_ai_settings_endpoint(
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        return _effective_ai_settings_payload()

    @app.put("/api/settings/ai")
    async def update_ai_settings_endpoint(
        payload: AISettingsUpdateRequest,
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        env_key = (os.getenv("LLM_API_KEY") or "").strip()
        apis_to_save: list[APIConnectionConfig] = []
        for idx, item in enumerate(payload.apis, start=1):
            conn_id = item.id.strip() or f"api-{idx}"
            apis_to_save.append(
                APIConnectionConfig(
                    id=conn_id,
                    index=idx,
                    provider=item.provider,
                    label=item.label,
                    api_key=item.api_key,
                    base_url=item.base_url,
                )
            )
        # Seed env key into api-1 if no stored key exists yet and incoming key is blank
        existing_rt = load_llm_runtime_settings()
        has_existing_api1 = bool(
            existing_rt
            and (
                existing_rt.api_key.strip()
                or any(a.id == apis_to_save[0].id and a.api_key.strip() for a in existing_rt.apis)
            )
        )
        if not apis_to_save[0].api_key.strip() and not has_existing_api1 and env_key:
            apis_to_save[0].api_key = env_key

        features_to_save = {
            k: AIFeatureConfig(
                api_id=v.api_id,
                model=v.model,
                fallback_model=v.fallback_model,
                thinking_level=v.thinking_level,
                fallback_thinking_level=v.fallback_thinking_level,
                web_search=v.web_search,
                settings=v.settings,
            )
            for k, v in payload.features.items()
        }
        try:
            save_ai_runtime_settings(apis_to_save, features_to_save, preserve_existing_key=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _effective_ai_settings_payload()

    @app.post("/api/settings/llm/models")
    async def list_llm_models_endpoint(
        request: Request,
        payload: LLMModelsRequest | None = None,
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        lang = get_request_lang(request)
        settings = get_settings()
        runtime = load_llm_runtime_settings()

        req_api_id = (payload.api_id if payload else "").strip()
        req_provider = (payload.provider if payload else "").strip().lower()
        req_key = (payload.api_key if payload else "").strip()
        req_base_url = (payload.base_url if payload else "").strip()

        matched_api: APIConnectionConfig | None = None
        if req_api_id and runtime and runtime.apis:
            for item in runtime.apis:
                if item.id == req_api_id:
                    matched_api = item
                    break

        if matched_api is not None:
            saved_provider = matched_api.provider.strip().lower()
            provider = (req_provider or saved_provider).strip().lower()
            norm_saved = "other" if saved_provider == "custom" else saved_provider
            norm_target = "other" if provider == "custom" else provider
            if norm_target == norm_saved:
                saved_base = matched_api.base_url.strip().rstrip("/")
                target_base = req_base_url.rstrip("/")
                base_changed = bool(target_base and target_base != saved_base)
                if base_changed:
                    api_key = req_key
                    base_url = req_base_url
                else:
                    api_key = (
                        req_key
                        or matched_api.api_key.strip()
                        or ((os.getenv("LLM_API_KEY") or "").strip() if matched_api.index == 1 else "")
                    )
                    base_url = req_base_url or matched_api.base_url.strip()
            else:
                api_key = req_key
                base_url = req_base_url
                if not api_key and norm_target != "ollama":
                    return {
                        "ok": False,
                        "models": [],
                        "count": 0,
                        "source": "error",
                        "detail": t(
                            "backend.llm.cross_provider_key_error",
                            lang,
                            target_provider=provider,
                            saved_provider=saved_provider,
                        ),
                    }
        else:
            saved_provider = (
                (runtime.provider if runtime and runtime.provider else "")
                or settings.llm_provider
            ).strip().lower()
            provider = (req_provider or saved_provider).strip().lower()

            norm_saved = "other" if saved_provider == "custom" else saved_provider
            norm_target = "other" if provider == "custom" else provider

            if norm_target == norm_saved:
                api_key = (
                    req_key
                    or (runtime.api_key if runtime and runtime.api_key else "")
                    or (os.getenv("LLM_API_KEY") or "")
                ).strip()
                base_url = (
                    req_base_url
                    or (runtime.base_url if runtime and runtime.base_url else "")
                    or (os.getenv("LLM_BASE_URL") or "")
                ).strip()
            else:
                api_key = req_key
                base_url = req_base_url
                if not api_key and norm_target != "ollama":
                    return {
                        "ok": False,
                        "models": [],
                        "count": 0,
                        "source": "error",
                        "detail": t(
                            "backend.llm.cross_provider_key_error",
                            lang,
                            target_provider=provider,
                            saved_provider=saved_provider,
                        ),
                    }

        try:
            models, source = await list_available_models(
                provider, api_key=api_key, base_url=base_url
            )
            return {
                "ok": True,
                "models": models,
                "count": len(models),
                "source": source,
                "detail": t("backend.llm.models_found", lang, count=len(models)),
            }
        except LLMError as exc:
            return {
                "ok": False,
                "models": [],
                "count": 0,
                "source": "error",
                "detail": str(exc),
            }

    @app.post("/api/auth/setup")
    async def auth_setup(
        payload: AuthSetupRequest,
        response: Response,
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        runtime_sys = load_system_runtime_settings()
        sec_mode = runtime_sys.security_mode if runtime_sys is not None else "unset"
        has_owner = session.scalars(select(UserAccount)).first() is not None
        if has_owner or sec_mode != "unset":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Security setup has already been completed.",
            )
        bind_host = (os.getenv("BIND_HOST") or "127.0.0.1").strip()
        if payload.mode == "none":
            if not _is_loopback_host(bind_host):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Passwordless mode is only allowed on loopback (127.0.0.1).",
                )
            base_sys = runtime_sys or SystemRuntimeSettings()
            base_sys.security_mode = "none"
            save_system_runtime_settings(base_sys)
            return {"status": "ok", "security_mode": "none"}

        if len((payload.password or "").strip()) < 8:
            raise HTTPException(
                status_code=422,
                detail="Password must be at least 8 characters.",
            )
        owner_id = f"user_{uuid.uuid4().hex[:12]}"
        owner = UserAccount(
            user_id=owner_id,
            email=(payload.email or "admin@local").strip().lower(),
            password_hash=hash_password(payload.password.strip()),
            full_name="Owner",
        )
        session.add(owner)
        session.flush()
        _migrate_default_user_data(session, owner_id)
        session.commit()
        base_sys = runtime_sys or SystemRuntimeSettings()
        base_sys.security_mode = "password"
        save_system_runtime_settings(base_sys)
        token = create_access_token(owner_id, email=owner.email)
        _set_session_cookie(response, token)
        return {
            "status": "ok",
            "security_mode": "password",
            "user_id": owner_id,
            "access_token": token,
            "token_type": "bearer",
        }

    @app.post("/api/auth/register")
    async def register(
        payload: RegisterRequest,
        response: Response,
        session: Session = Depends(get_db_session),
    ) -> dict[str, str]:
        runtime_sys = load_system_runtime_settings()
        if (
            runtime_sys is not None
            and runtime_sys.security_mode == "password"
            and session.scalars(select(UserAccount)).first() is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Public registration is closed after owner setup.",
            )
        existing = session.scalars(
            select(UserAccount).where(UserAccount.email == payload.email.lower())
        ).first()
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email is already registered.",
            )
        user_id = f"user_{uuid.uuid4().hex[:12]}"
        user = UserAccount(
            user_id=user_id,
            email=payload.email.lower(),
            password_hash=hash_password(payload.password),
            full_name=payload.full_name,
        )
        session.add(user)
        session.commit()
        token = create_access_token(user.user_id, email=user.email)
        _set_session_cookie(response, token)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user_id": user.user_id,
        }

    @app.post("/api/auth/login")
    async def login(
        payload: LoginRequest,
        request: Request,
        response: Response,
        session: Session = Depends(get_db_session),
    ) -> dict[str, str]:
        client_host = request.client.host if request.client else "unknown"
        rate_key = f"{client_host}:{payload.email.lower()}"
        if login_limiter.is_blocked(rate_key):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Please wait 5 minutes.",
            )
        user = session.scalars(
            select(UserAccount).where(UserAccount.email == payload.email.lower())
        ).first()
        if (
            user is None
            or not user.is_active
            or not verify_password(payload.password, user.password_hash)
        ):
            login_limiter.record_failure(rate_key)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )
        login_limiter.clear(rate_key)
        token = create_access_token(user.user_id, email=user.email)
        _set_session_cookie(response, token)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user_id": user.user_id,
        }

    @app.post("/api/auth/logout")
    async def logout(response: Response) -> dict[str, bool]:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    async def me(user_id: str = Depends(get_current_user)) -> dict[str, str]:
        return {"user_id": user_id}

    @app.get("/api/cv/status")
    async def cv_status(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        versions_count = int(
            session.scalar(
                select(func.count(ResumeVersion.id)).where(
                    ResumeVersion.user_id == user_id
                )
            )
            or 0
        )
        profile = session.scalars(
            select(CandidateProfile)
            .where(CandidateProfile.user_id == user_id)
            .order_by(CandidateProfile.id.asc())
        ).first()
        if profile is None:
            return {
                "has_profile": False,
                "is_confirmed": False,
                "versions_count": versions_count,
            }
        is_confirmed = bool(profile.is_confirmed)
        if versions_count == 0 and is_confirmed:
            profile.is_confirmed = False
            profile.raw_cv_path = None
            profile.parsed_resume_json = None
            session.commit()
            is_confirmed = False
        return {
            "has_profile": True,
            "profile_id": profile.id,
            "is_confirmed": False if versions_count == 0 else is_confirmed,
            "versions_count": versions_count,
            "full_name": profile.full_name,
            "email": profile.email,
            "phone": profile.phone,
            "location": profile.location,
            "parsed_resume_json": profile.parsed_resume_json,
        }

    @app.post("/api/cv/upload")
    async def cv_upload(
        request: Request,
        file: UploadFile = File(...),
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        storage: StorageBackend = Depends(get_storage_dep),
    ) -> dict[str, Any]:
        llm = _resolve_task_llm(request, "cv_parse")
        lang = get_request_lang(request)
        orig_name = Path(file.filename or "resume.txt").name
        suffix = Path(orig_name).suffix.lower() or ".txt"
        if suffix not in {".pdf", ".doc", ".docx", ".txt", ".md"}:
            raise HTTPException(
                status_code=400,
                detail=t("backend.cv.invalid_extension", lang),
            )
        max_cv_bytes = 10 * 1024 * 1024
        chunks: list[bytes] = []
        total_bytes = 0
        while True:
            chunk = await file.read(65536)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_cv_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="CV file exceeds the 10 MB size limit.",
                )
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
        saved_upload_path = storage.save_bytes(
            f"uploads/{user_id}/{int(time.time())}_{orig_name}", raw_bytes
        )
        with NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(raw_bytes)
            tmp_path = Path(tmp.name)
        try:
            text = extract_resume_text(tmp_path)
            canonical = await parse_resume_to_canonical(text, llm)
        except ValueError as exc:
            logger.warning("CV upload validation/parse failed for %s: %s", orig_name, exc)
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMError as exc:
            logger.warning("CV upload LLM failed for %s: %s", orig_name, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=t("backend.cv.llm_unavailable", lang, error=str(exc)),
            ) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
        profile = upsert_candidate_profile(
            session,
            canonical,
            raw_cv_path=saved_upload_path,
            user_id=user_id,
            is_confirmed=False,
        )
        return {
            "status": "parsed",
            "profile_id": profile.id,
            "is_confirmed": profile.is_confirmed,
            "canonical_resume": canonical.model_dump(mode="json"),
        }

    @app.post("/api/cv/confirm")
    async def cv_confirm(
        payload: ConfirmCVRequest | None = None,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        try:
            profile, resume_ver = confirm_candidate_profile(
                session,
                user_id=user_id,
                overrides=payload.overrides if payload else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "status": "confirmed",
            "profile_id": profile.id,
            "is_confirmed": profile.is_confirmed,
            "resume_version_id": resume_ver.id,
        }

    @app.post("/api/cv/tailor/{job_id}")
    async def cv_tailor(
        job_id: int,
        request: Request,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        storage: StorageBackend = Depends(get_storage_dep),
    ) -> dict[str, Any]:
        llm = _resolve_task_llm(request, "cv_tailor")
        try:
            rv = await tailor_resume_for_job(session, llm, storage, user_id, job_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"LLM API anahtarı yapılandırılmamış veya ulaşılamıyor: {exc}",
            ) from exc
        return {
            "resume_version_id": rv.id,
            "job_id": rv.job_id,
            "is_tailored": rv.is_tailored,
            "pdf_path": rv.pdf_path,
        }

    @app.get("/api/cv/versions")
    async def list_cv_versions(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        rows = session.scalars(
            select(ResumeVersion)
            .where(ResumeVersion.user_id == user_id)
            .order_by(ResumeVersion.id.desc())
        ).all()
        return {
            "versions": [
                {
                    "id": rv.id,
                    "name": rv.name,
                    "is_tailored": rv.is_tailored,
                    "job_id": rv.job_id,
                    "pdf_path": rv.pdf_path,
                    "source_file_path": rv.source_file_path,
                    "page_count": rv.page_count,
                    "created_at": rv.created_at.isoformat() if rv.created_at else None,
                }
                for rv in rows
            ]
        }

    @app.patch("/api/cv/versions/{version_id}")
    async def rename_cv_version(
        version_id: int,
        payload: RenameCVVersionRequest,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        clean_name = payload.name.strip()
        if not clean_name:
            raise HTTPException(status_code=422, detail="CV adı boş olamaz.")
        rv = session.get(ResumeVersion, version_id)
        if rv is None or rv.user_id != user_id:
            raise HTTPException(status_code=404, detail="Resume version not found.")
        rv.name = clean_name
        session.commit()
        return {
            "id": rv.id,
            "name": rv.name,
            "is_tailored": rv.is_tailored,
            "job_id": rv.job_id,
            "pdf_path": rv.pdf_path,
            "source_file_path": rv.source_file_path,
            "page_count": rv.page_count,
            "created_at": rv.created_at.isoformat() if rv.created_at else None,
        }

    def _read_version_bytes(
        rv: ResumeVersion, user_id: str, storage: StorageBackend
    ) -> tuple[bytes, str]:
        artifact_ref = rv.pdf_path or rv.source_file_path
        if not artifact_ref:
            raise HTTPException(status_code=404, detail="No file associated with this version.")

        file_bytes: bytes | None = None
        if rv.job_id is not None and str(artifact_ref).lower().endswith(".pdf"):
            candidate_key = f"resumes/{user_id}/job_{rv.job_id}_tailored.pdf"
            if storage.exists(candidate_key):
                file_bytes = storage.read_bytes(candidate_key)

        if file_bytes is None and hasattr(storage, "base_dir"):
            try:
                rel_key = Path(artifact_ref).resolve().relative_to(storage.base_dir).as_posix()
                if storage.exists(rel_key):
                    file_bytes = storage.read_bytes(rel_key)
            except ValueError:
                pass

        if file_bytes is None:
            try:
                if storage.exists(artifact_ref):
                    file_bytes = storage.read_bytes(artifact_ref)
            except (ValueError, FileNotFoundError):
                pass

        if file_bytes is None:
            direct_path = Path(artifact_ref)
            if direct_path.exists():
                file_bytes = direct_path.read_bytes()

        if file_bytes is None:
            raise HTTPException(status_code=404, detail="Artifact not found in storage.")

        return file_bytes, str(artifact_ref)

    @app.delete("/api/cv/versions/{version_id}")
    async def delete_cv_version(
        version_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        rv = session.get(ResumeVersion, version_id)
        if rv is None or rv.user_id != user_id:
            raise HTTPException(status_code=404, detail="Resume version not found.")

        apps = session.scalars(
            select(Application).where(Application.resume_version_id == rv.id)
        ).all()
        for app_row in apps:
            app_row.resume_version_id = None

        for path_str in (rv.pdf_path, rv.source_file_path):
            if path_str:
                try:
                    p = Path(path_str)
                    if p.is_file():
                        p.unlink(missing_ok=True)
                except Exception:
                    pass

        session.delete(rv)
        session.flush()
        remaining = int(
            session.scalar(
                select(func.count(ResumeVersion.id)).where(
                    ResumeVersion.user_id == user_id
                )
            )
            or 0
        )
        if remaining == 0:
            profiles = session.scalars(
                select(CandidateProfile).where(CandidateProfile.user_id == user_id)
            ).all()
            for profile in profiles:
                profile.is_confirmed = False
                profile.raw_cv_path = None
                profile.parsed_resume_json = None
        session.commit()
        return {"deleted": True, "id": version_id, "remaining": remaining}

    @app.get("/api/cv/preview/{version_id}")
    async def preview_cv_version(
        version_id: int,
        request: Request,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        storage: StorageBackend = Depends(get_storage_dep),
    ) -> Response:
        lang = get_request_lang(request)
        rv = session.get(ResumeVersion, version_id)
        if rv is None or rv.user_id != user_id:
            raise HTTPException(
                status_code=404,
                detail=t("backend.cv.not_found", lang),
            )

        file_bytes, artifact_ref = _read_version_bytes(rv, user_id, storage)
        ext = Path(artifact_ref).suffix.lower()
        if ext == ".docx":
            import hashlib as _hashlib

            digest = _hashlib.sha256(file_bytes).hexdigest()
            cache_dir = Path(get_settings().storage_local_dir) / ".pdf_cache"
            cache_file = cache_dir / f"{digest}.pdf"
            if cache_file.is_file():
                pdf_bytes = cache_file.read_bytes()
            else:
                pdf_bytes = await asyncio.to_thread(convert_docx_to_pdf_bytes, file_bytes)
                if pdf_bytes is None:
                    raise HTTPException(
                        status_code=422,
                        detail=t("backend.cv.docx_preview_libreoffice_missing", lang),
                    )
                try:
                    cache_dir.mkdir(parents=True, exist_ok=True)
                    cache_file.write_bytes(pdf_bytes)
                except OSError:
                    pass
        elif ext == ".pdf":
            pdf_bytes = file_bytes
        else:
            raise HTTPException(
                status_code=422,
                detail=t(
                    "backend.cv.preview_unsupported_format",
                    lang,
                    ext=ext or "this",
                ),
            )

        ascii_name = (
            rv.name.replace("—", "-").encode("ascii", "ignore").decode("ascii").strip()
            or "resume"
        )
        utf8_name = quote(f"{rv.name}.pdf")
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": (
                    f'inline; filename="{ascii_name}.pdf"; '
                    f"filename*=UTF-8''{utf8_name}"
                )
            },
        )

    @app.get("/api/cv/download/{version_id}")
    async def download_cv_version(
        version_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        storage: StorageBackend = Depends(get_storage_dep),
    ) -> Response:
        rv = session.get(ResumeVersion, version_id)
        if rv is None or rv.user_id != user_id:
            raise HTTPException(status_code=404, detail="Resume version not found.")
        file_bytes, artifact_ref = _read_version_bytes(rv, user_id, storage)

        ext = Path(artifact_ref).suffix.lower()
        if ext == ".docx":
            media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            dl_ext = ".docx"
        else:
            media_type = "application/pdf"
            dl_ext = ".pdf"

        ascii_name = (
            rv.name.replace("—", "-").encode("ascii", "ignore").decode("ascii").strip()
            or "resume"
        )
        utf8_name = quote(f"{rv.name}{dl_ext}")
        return Response(
            content=file_bytes,
            media_type=media_type,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{ascii_name}{dl_ext}"; '
                    f"filename*=UTF-8''{utf8_name}"
                )
            },
        )

    @app.get("/api/jobs")
    async def list_jobs(
        status_filter: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        base_stmt = select(Job).where(Job.user_id == user_id)
        if status_filter:
            base_stmt = base_stmt.where(Job.status == status_filter)
        total_count = int(
            session.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0
        )
        jobs = session.scalars(
            base_stmt.order_by(Job.id.desc()).offset(offset).limit(limit)
        ).all()
        policy = session.scalars(
            select(CompanyPolicy).where(CompanyPolicy.user_id == user_id)
        ).first()
        company_ai_enabled = bool(
            policy is not None
            and (
                (policy.whitelist_prompt or "").strip()
                or (policy.blacklist_prompt or "").strip()
            )
        )
        items = _serialize_jobs_batch(session, jobs, user_id)
        return {
            "count": len(items),
            "total": total_count,
            "limit": limit,
            "offset": offset,
            "company_ai_enabled": company_ai_enabled,
            "jobs": items,
        }

    @app.get("/api/settings/ai/usage")
    async def get_ai_usage_endpoint(
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        return get_llm_usage_summary()

    @app.post("/api/jobs/{job_id}/outreach")
    async def generate_job_outreach_endpoint(
        job_id: int,
        request: Request,
        payload: dict[str, Any] | None = None,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        req_lang = str((payload or {}).get("lang") or get_request_lang(request) or "en").strip().lower()
        target_lang = "tr" if req_lang.startswith("tr") else "en"
        force = bool((payload or {}).get("force", False))

        meta = dict(job.metadata_json or {}) if isinstance(job.metadata_json, dict) else {}
        outreach_map = dict(meta.get("outreach") or {}) if isinstance(meta.get("outreach"), dict) else {}
        cached = outreach_map.get(target_lang)
        if not force and isinstance(cached, dict) and (cached.get("cover_letter") or cached.get("recruiter_message")):
            return {
                "job_id": job.id,
                "lang": target_lang,
                "cached": True,
                "cover_letter": cached.get("cover_letter", ""),
                "recruiter_message": cached.get("recruiter_message", ""),
            }

        canonical = _load_user_canonical_resume(session, user_id)
        try:
            llm = _resolve_task_llm(request, "cv_tailor")
        except HTTPException:
            llm = _resolve_task_llm(request, "match")
        draft = await generate_outreach(llm, job, canonical, lang=target_lang)
        outreach_map[target_lang] = draft.model_dump(mode="json")
        meta["outreach"] = outreach_map
        job.metadata_json = meta
        session.commit()
        record_llm_usage(
            "outreach",
            getattr(llm, "provider", "llm"),
            getattr(llm, "model", ""),
        )
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "action": "outreach_generated"},
            user_id=user_id,
        )
        return {
            "job_id": job.id,
            "lang": target_lang,
            "cached": False,
            "cover_letter": draft.cover_letter,
            "recruiter_message": draft.recruiter_message,
        }

    @app.post("/api/jobs/{job_id}/interview-prep")
    async def generate_job_interview_prep_endpoint(
        job_id: int,
        request: Request,
        payload: dict[str, Any] | None = None,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        req_lang = str((payload or {}).get("lang") or get_request_lang(request) or "en").strip().lower()
        target_lang = "tr" if req_lang.startswith("tr") else "en"
        force = bool((payload or {}).get("force", False))

        meta = dict(job.metadata_json or {}) if isinstance(job.metadata_json, dict) else {}
        prep_map = dict(meta.get("interview_prep") or {}) if isinstance(meta.get("interview_prep"), dict) else {}
        cached = prep_map.get(target_lang)
        if not force and isinstance(cached, dict) and cached.get("company_brief"):
            return {"job_id": job.id, "lang": target_lang, "cached": True, **cached}

        canonical = _load_user_canonical_resume(session, user_id)
        comp = (
            session.get(Company, job.company_id)
            if job.company_id is not None
            else _find_company_by_name(session, user_id, job.company_name or "")
        )
        try:
            llm = _resolve_task_llm(request, "cv_tailor")
        except HTTPException:
            llm = _resolve_task_llm(request, "match")
        brief = await generate_interview_prep(
            llm,
            job,
            canonical,
            company_profile=comp.company_profile_json if comp else None,
            lang=target_lang,
        )
        brief_dict = brief.model_dump(mode="json")
        prep_map[target_lang] = brief_dict
        meta["interview_prep"] = prep_map
        job.metadata_json = meta
        session.commit()
        record_llm_usage(
            "interview_prep",
            getattr(llm, "provider", "llm"),
            getattr(llm, "model", ""),
        )
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "action": "interview_prep_generated"},
            user_id=user_id,
        )
        return {"job_id": job.id, "lang": target_lang, "cached": False, **brief_dict}

    @app.get("/api/analytics/summary")
    async def analytics_summary_endpoint(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        jobs = session.scalars(select(Job).where(Job.user_id == user_id)).all()
        job_ids = [j.id for j in jobs]
        funnel = {
            "total_jobs": len(jobs),
            "open": 0,
            "ready_to_submit": 0,
            "needs_human_input": 0,
            "applied": 0,
            "applied_by_app": 0,
            "applied_by_user": 0,
            "already_applied_external": 0,
            "skipped": 0,
            "failed": 0,
        }
        company_counts: dict[str, list[int | None]] = {}
        eval_scores_by_job: dict[int, int] = {}
        if job_ids:
            for ev in session.scalars(
                select(JobEvaluation)
                .where(JobEvaluation.job_id.in_(job_ids), JobEvaluation.score.is_not(None))
                .order_by(JobEvaluation.id.asc())
            ).all():
                if ev.score is not None:
                    eval_scores_by_job[ev.job_id] = int(ev.score)

        for j in jobs:
            st = j.status
            if st in {JobStatus.OPEN.value, JobStatus.DISCOVERED.value}:
                funnel["open"] += 1
            elif st == JobStatus.READY_TO_SUBMIT.value:
                funnel["ready_to_submit"] += 1
            elif st == JobStatus.NEEDS_HUMAN_INPUT.value:
                funnel["needs_human_input"] += 1
            elif st == JobStatus.APPLIED.value:
                funnel["applied"] += 1
                src = j.application_source
                if src == ApplicationSource.APPLIED_BY_APP.value:
                    funnel["applied_by_app"] += 1
                elif src == ApplicationSource.APPLIED_BY_USER.value:
                    funnel["applied_by_user"] += 1
                elif src == ApplicationSource.ALREADY_APPLIED_EXTERNAL.value:
                    funnel["already_applied_external"] += 1
            elif st == JobStatus.SKIPPED_BY_USER.value:
                funnel["skipped"] += 1
            elif st == JobStatus.FAILED.value:
                funnel["failed"] += 1
            cname = (j.company_name or "").strip() or "Unknown"
            company_counts.setdefault(cname, []).append(eval_scores_by_job.get(j.id))

        all_scores = list(eval_scores_by_job.values())
        avg_score = round(sum(all_scores) / len(all_scores), 1) if all_scores else None
        top_companies = sorted(
            [
                {
                    "company_name": name,
                    "job_count": len(sc_list),
                    "avg_score": (
                        round(
                            sum(s for s in sc_list if s is not None)
                            / len([s for s in sc_list if s is not None]),
                            1,
                        )
                        if any(s is not None for s in sc_list)
                        else None
                    ),
                }
                for name, sc_list in company_counts.items()
            ],
            key=lambda x: x["job_count"],
            reverse=True,
        )[:5]

        rv_rows = session.scalars(
            select(ResumeVersion).where(ResumeVersion.user_id == user_id)
        ).all()
        rv_name_map = {rv.id: rv.name for rv in rv_rows}
        cv_stats_map: dict[int, dict[str, Any]] = {}
        for app_row in session.scalars(
            select(Application).where(
                Application.user_id == user_id,
                Application.resume_version_id.is_not(None),
            )
        ).all():
            rv_id = int(app_row.resume_version_id)  # type: ignore[arg-type]
            entry = cv_stats_map.setdefault(
                rv_id,
                {
                    "resume_version_id": rv_id,
                    "name": rv_name_map.get(rv_id, f"CV #{rv_id}"),
                    "applications_count": 0,
                    "submitted_count": 0,
                    "dry_run_count": 0,
                },
            )
            entry["applications_count"] += 1
            if app_row.dry_run:
                entry["dry_run_count"] += 1
            elif app_row.status == "submitted":
                entry["submitted_count"] += 1

        return {
            "funnel": funnel,
            "avg_match_score": avg_score,
            "top_companies": top_companies,
            "cv_ab_stats": list(cv_stats_map.values()),
        }

    async def _reevaluate_company_for_job(
        session: Session,
        request: Request,
        job: Job,
        policy: CompanyPolicy | None,
        user_id: str,
        lang: str,
    ) -> None:
        """Re-run AI company qualification for a job's company and link company_id."""
        if not (job.company_name or "").strip():
            return
        try:
            company_llm = _resolve_task_llm(request, "company_qualifier")
        except HTTPException:
            company_llm = _resolve_task_llm(request, "match")
        context = f"{job.title}\n{job.location}\n{job.description or ''}".strip()
        await CompanyQualifier(company_llm, summary_lang=lang).qualify_company(
            session,
            job.company_name,
            context,
            policy=policy,
            user_id=user_id,
            commit=True,
        )
        comp = _find_company_by_name(session, user_id, job.company_name)
        if comp is not None and job.company_id != comp.id:
            job.company_id = comp.id
            session.commit()

    def _get_prefilter_config(policy: CompanyPolicy | None) -> PreFilterConfig:
        raw_mode = (policy.filter_mode if policy else "blacklist_only") or "blacklist_only"
        mode: Literal["blacklist_only", "whitelist_only", "auto_qualify"] = (
            raw_mode
            if raw_mode in {"blacklist_only", "whitelist_only", "auto_qualify"}
            else "blacklist_only"
        )
        return PreFilterConfig(filter_mode=mode)

    @app.post("/api/jobs/reevaluate-batch")
    async def reevaluate_jobs_batch(
        payload: ReevaluateBatchRequest,
        request: Request,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        lang = get_request_lang(request)
        stmt = select(Job).where(Job.user_id == user_id)
        if payload.job_ids is not None:
            if not payload.job_ids:
                return {"count": 0, "failed": 0, "scope": payload.scope, "jobs": []}
            stmt = stmt.where(Job.id.in_(payload.job_ids))
        else:
            stmt = stmt.where(Job.status != JobStatus.SKIPPED_BY_USER.value)
        jobs = list(session.scalars(stmt.order_by(Job.id.desc()).limit(50)).all())
        if not jobs:
            return {"count": 0, "failed": 0, "scope": payload.scope, "jobs": []}

        policy = session.scalars(
            select(CompanyPolicy).where(CompanyPolicy.user_id == user_id)
        ).first()
        min_match_score = payload.min_score if payload.min_score is not None else 60
        failed_count = 0

        if payload.scope in {"company", "both"}:
            seen_companies: set[str] = set()
            for job in jobs:
                key = (job.company_name or "").strip().casefold()
                if not key or key in seen_companies:
                    continue
                seen_companies.add(key)
                try:
                    await _reevaluate_company_for_job(
                        session, request, job, policy, user_id, lang
                    )
                except LLMError as exc:
                    logger.warning("Batch company re-evaluate failed for %s: %s", job.company_name, exc)
                    failed_count += 1
            # Ensure all jobs sharing a company name are linked to the updated Company row
            for job in jobs:
                comp = _find_company_by_name(session, user_id, job.company_name or "")
                if comp is not None and job.company_id != comp.id:
                    job.company_id = comp.id
            session.commit()

        if payload.scope in {"job", "both"}:
            canonical = _load_user_canonical_resume(session, user_id)
            pf_cfg = _get_prefilter_config(policy)
            match_llm = _resolve_task_llm(request, "match")
            evaluator = JobEvaluator(
                match_llm, min_match_score=min_match_score, summary_lang=lang
            )

            to_eval: list[Job] = []
            for job in jobs:
                pf = pre_filter_job(job, pf_cfg, session=session, user_id=user_id)
                if not pf.passed:
                    session.add(
                        JobEvaluation(
                            user_id=user_id,
                            job_id=job.id,
                            score=None,
                            passed_prefilter=False,
                            decision="filtered_out",
                            reasoning="; ".join(pf.reasons),
                        )
                    )
                else:
                    to_eval.append(job)
            session.commit()

            sem = asyncio.Semaphore(3)

            async def _eval_one(target_job: Job) -> tuple[Job, Any | None, Exception | None]:
                async with sem:
                    try:
                        res = await evaluator.evaluate(target_job, canonical)
                        return target_job, res, None
                    except Exception as exc:
                        return target_job, None, exc

            eval_outcomes = await asyncio.gather(*[_eval_one(j) for j in to_eval])
            for target_job, res, err in eval_outcomes:
                if err is not None or res is None:
                    logger.warning("Batch job re-evaluate failed for job %s: %s", target_job.id, err)
                    failed_count += 1
                    continue
                decision = "match" if res.match_score >= min_match_score else "low_match"
                session.add(
                    JobEvaluation(
                        user_id=user_id,
                        job_id=target_job.id,
                        score=float(res.match_score),
                        passed_prefilter=True,
                        decision=decision,
                        reasoning=res.reasoning,
                        details_json={
                            "matched_skills": res.matched_skills,
                            "missing_skills": res.missing_skills,
                            "recommended_action": res.recommended_action,
                        },
                    )
                )
            session.commit()

        updated_jobs = [_serialize_job(session, job, user_id) for job in jobs]
        return {
            "count": len(updated_jobs),
            "failed": failed_count,
            "scope": payload.scope,
            "jobs": updated_jobs,
        }

    @app.post("/api/jobs/{job_id}/reevaluate")
    async def reevaluate_single_job(
        job_id: int,
        payload: ReevaluateJobRequest,
        request: Request,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        lang = get_request_lang(request)
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")

        policy = session.scalars(
            select(CompanyPolicy).where(CompanyPolicy.user_id == user_id)
        ).first()
        min_match_score = payload.min_score if payload.min_score is not None else 60

        try:
            if payload.scope in {"company", "both"}:
                await _reevaluate_company_for_job(
                    session, request, job, policy, user_id, lang
                )

            if payload.scope in {"job", "both"}:
                canonical = _load_user_canonical_resume(session, user_id)
                pf_cfg = _get_prefilter_config(policy)
                pf = pre_filter_job(job, pf_cfg, session=session, user_id=user_id)
                if not pf.passed:
                    session.add(
                        JobEvaluation(
                            user_id=user_id,
                            job_id=job.id,
                            score=None,
                            passed_prefilter=False,
                            decision="filtered_out",
                            reasoning="; ".join(pf.reasons),
                        )
                    )
                    session.commit()
                else:
                    match_llm = _resolve_task_llm(request, "match")
                    eval_res, eval_row = await JobEvaluator(
                        match_llm, min_match_score=min_match_score, summary_lang=lang
                    ).evaluate_and_save(session, job, canonical, commit=False)
                    eval_row.decision = (
                        "match" if eval_res.match_score >= min_match_score else "low_match"
                    )
                    session.commit()
        except HTTPException:
            raise
        except LLMError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=t("backend.cv.llm_unavailable", lang, error=str(exc)),
            ) from exc

        return {
            "scope": payload.scope,
            "job": _serialize_job(session, job, user_id),
        }

    @app.post("/api/jobs/{job_id}/translate")
    async def translate_job_description(
        job_id: int,
        payload: TranslateJobRequest,
        request: Request,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        lang = get_request_lang(request)
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")

        norm_desc = normalize_job_description(job.description)
        if not norm_desc:
            raise HTTPException(status_code=422, detail="Job description is empty.")

        meta = dict(job.metadata_json or {}) if isinstance(job.metadata_json, dict) else {}
        existing_translations = (
            dict(meta.get("translations") or {})
            if isinstance(meta.get("translations"), dict)
            else {}
        )
        cached_val = existing_translations.get(payload.target_lang)
        if not payload.force and isinstance(cached_val, str) and cached_val.strip():
            clean_cached = normalize_job_description(cached_val)
            return {
                "job_id": job.id,
                "target_lang": payload.target_lang,
                "translated_text": clean_cached,
                "cached": True,
                "job": _serialize_job(session, job, user_id),
            }

        try:
            llm = _resolve_task_llm(request, "translator")
        except HTTPException:
            llm = _resolve_task_llm(request, "match")

        target_name = "Turkish" if payload.target_lang == "tr" else "English"
        system_prompt = (
            f"You are a professional technical translator. Translate the job description faithfully into {target_name}. "
            "Preserve section headings, paragraph breaks, and bullet points ('- '). "
            "Keep technical terms, tool names, programming languages, and company names intact. "
            "Return ONLY the translated job description text with no preamble, notes, or markdown code fences."
        )
        try:
            raw_translated = await llm.generate_text(
                norm_desc[:12000],
                system=system_prompt,
                temperature=0.1,
            )
        except LLMError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=t("backend.cv.llm_unavailable", lang, error=str(exc)),
            ) from exc

        cleaned_translated = normalize_job_description(raw_translated)
        existing_translations[payload.target_lang] = cleaned_translated
        meta["translations"] = existing_translations
        # Assign a fresh dict so SQLAlchemy detects the JSON column change
        job.metadata_json = meta
        session.commit()

        return {
            "job_id": job.id,
            "target_lang": payload.target_lang,
            "translated_text": cleaned_translated,
            "cached": False,
            "job": _serialize_job(session, job, user_id),
        }

    @app.post("/api/jobs/{job_id}/approve")
    async def approve_job(
        job_id: int,
        request: Request,
        payload: ApproveJobRequest | None = None,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        allowed_approve_statuses = {
            JobStatus.OPEN.value,
            JobStatus.DISCOVERED.value,
            JobStatus.NEEDS_HUMAN_INPUT.value,
            JobStatus.FAILED.value,
        }
        if job.status not in allowed_approve_statuses:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Job status is {job.status}, expected one of "
                    f"{sorted(allowed_approve_statuses)}."
                ),
            )

        req_source = payload.resume_source if payload else None
        raw_rv_id = payload.resume_version_id if payload else None
        # Backward compatibility: if resume_source omitted, infer app_cv when resume_version_id is passed
        if req_source is None:
            effective_source = "app_cv" if raw_rv_id is not None else "linkedin_default"
        else:
            effective_source = req_source

        linkedin_resume_name = (
            (payload.linkedin_resume_name or "").strip() if payload else ""
        ) or None
        if effective_source == "linkedin_named" and not linkedin_resume_name:
            raise HTTPException(
                status_code=422,
                detail="Please select a LinkedIn CV name.",
            )

        chosen_rv_id = raw_rv_id if effective_source == "app_cv" else None
        if chosen_rv_id is not None:
            rv = session.get(ResumeVersion, chosen_rv_id)
            if rv is None or rv.user_id != user_id:
                raise HTTPException(status_code=404, detail="Resume version not found.")

        settings = get_settings()
        try:
            result = prepare_or_submit_application(
                session,
                job,
                user_id,
                resume_source=effective_source,
                linkedin_resume_name=linkedin_resume_name,
                resume_version_id=chosen_rv_id,
                dry_run=settings.dry_run,
                daily_apply_limit=settings.daily_apply_limit,
                actor=user_id,
            )
            get_event_bus().publish(
                "job_updated",
                {"job_id": job.id, "status": result["status"], "action": "approved"},
                user_id=user_id,
            )
            return result
        except DailyApplyLimitExceededError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
            ) from exc
        except HTTPException:
            raise
        except Exception as exc:
            session.rollback()
            try:
                failed_job = session.get(Job, job_id)
                if failed_job is not None and failed_job.status == JobStatus.APPLYING.value:
                    meta = (
                        dict(failed_job.metadata_json or {})
                        if isinstance(failed_job.metadata_json, dict)
                        else {}
                    )
                    meta["last_error"] = str(exc)
                    failed_job.metadata_json = meta
                    transition_job_status(
                        session,
                        failed_job,
                        JobStatus.FAILED,
                        reason=str(exc)[:300],
                        actor=user_id,
                        commit=True,
                    )
                    get_event_bus().publish(
                        "job_updated",
                        {"job_id": failed_job.id, "status": failed_job.status, "action": "failed"},
                        user_id=user_id,
                    )
            except Exception:
                session.rollback()
            raise HTTPException(
                status_code=500, detail=t("backend.scan.failed", get_request_lang(request), error=str(exc))
            ) from exc

    @app.post("/api/jobs/{job_id}/confirm-submitted")
    async def confirm_submitted_endpoint(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.status != JobStatus.READY_TO_SUBMIT.value:
            raise HTTPException(
                status_code=409,
                detail="Only READY_TO_SUBMIT jobs can be confirmed as submitted.",
            )
        result = confirm_assisted_submission(session, job, user_id)
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "status": result["status"], "action": "confirmed_submitted"},
            user_id=user_id,
        )
        return result

    @app.post("/api/jobs/{job_id}/cancel-ready")
    async def cancel_ready_endpoint(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.status != JobStatus.READY_TO_SUBMIT.value:
            raise HTTPException(
                status_code=409,
                detail="Only READY_TO_SUBMIT jobs can be cancelled.",
            )
        result = cancel_assisted_submission(session, job, user_id)
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "status": result["status"], "action": "cancelled_ready"},
            user_id=user_id,
        )
        return result

    @app.get("/api/linkedin/resumes")
    async def list_linkedin_resumes(
        user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        saved = load_linkedin_resumes(user_id=user_id)
        return saved.model_dump(mode="json")

    @app.post("/api/linkedin/resumes/sync")
    async def sync_linkedin_resumes(
        user_id: str = Depends(get_current_user),
        engine: JobSourceEngine = Depends(get_engine_dep),
    ) -> dict[str, Any]:
        if not hasattr(engine, "fetch_linkedin_resumes"):
            raise HTTPException(
                status_code=501,
                detail="LinkedIn resume sync is not supported by this engine.",
            )
        async def _sync_resumes() -> list[Any]:
            try:
                return await engine.fetch_linkedin_resumes()
            finally:
                if hasattr(engine, "close"):
                    try:
                        await engine.close()
                    except Exception:
                        pass

        try:
            items = await get_browser_coordinator().run_exclusive(
                "resume_sync",
                "Sync LinkedIn CVs",
                _sync_resumes,
                user_id=user_id,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Could not sync LinkedIn CVs: {exc}",
            ) from exc
        saved = save_linkedin_resumes(items, user_id=user_id, merge=False)
        return {
            "ok": True,
            "count": len(saved.resumes),
            **saved.model_dump(mode="json"),
        }

    @app.post("/api/jobs/{job_id}/mark-applied")
    async def mark_job_applied(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        allowed_statuses = {
            JobStatus.OPEN.value,
            JobStatus.DISCOVERED.value,
            JobStatus.NEEDS_HUMAN_INPUT.value,
        }
        if job.status not in allowed_statuses:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Job status is {job.status}, expected one of "
                    f"{sorted(allowed_statuses)}."
                ),
            )
        job.application_source = ApplicationSource.APPLIED_BY_USER.value
        app_row = Application(
            user_id=user_id,
            job_id=job.id,
            apply_channel=f"{job.source}_external_manual",
            status="submitted",
            dry_run=False,
            submitted_at=utcnow(),
        )
        session.add(app_row)
        transition_job_status(
            session,
            job,
            JobStatus.APPLIED,
            reason="Marked applied by user",
            actor=user_id,
            commit=True,
        )
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "status": job.status, "action": "marked_applied"},
            user_id=user_id,
        )
        return {
            "job_id": job.id,
            "status": job.status,
            "application_source": job.application_source,
        }

    @app.post("/api/jobs/{job_id}/unmark-applied")
    async def unmark_job_applied(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        if (
            job.status != JobStatus.APPLIED.value
            or job.application_source != ApplicationSource.APPLIED_BY_USER.value
        ):
            raise HTTPException(
                status_code=409,
                detail="Only manually marked applied jobs can be undone.",
            )
        latest_manual = session.scalars(
            select(Application)
            .where(
                Application.job_id == job.id,
                Application.user_id == user_id,
                Application.apply_channel.like("%_external_manual"),
                Application.status == "submitted",
            )
            .order_by(Application.id.desc())
        ).first()
        if latest_manual is not None:
            latest_manual.status = "reverted"
        transition_job_status(
            session,
            job,
            JobStatus.OPEN,
            reason="Unmarked applied by user",
            actor=user_id,
            commit=True,
        )
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "status": job.status, "action": "unmarked_applied"},
            user_id=user_id,
        )
        return {
            "job_id": job.id,
            "status": job.status,
            "application_source": job.application_source,
        }

    @app.post("/api/jobs/apply-url")
    async def apply_single_url(
        payload: ApplyUrlRequest,
        request: Request,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        engine: JobSourceEngine = Depends(get_engine_dep),
    ) -> dict[str, Any]:
        if hasattr(engine, "close"):
            try:
                await engine.close()
            except Exception:
                pass
        raise HTTPException(
            status_code=503,
            detail="Single URL Apply is temporarily disabled pending real-DOM Easy Apply verification (Phase 3.3).",
        )
        job = session.scalars(
            select(Job).where(
                Job.user_id == user_id,
                Job.source == "linkedin",
                Job.external_job_id == job_id_ext,
            )
        ).first()
        if job is None:
            job = Job(
                user_id=user_id,
                source="linkedin",
                external_job_id=job_id_ext,
                title=f"LinkedIn Job {job_id_ext}",
                url=payload.url,
                apply_type="easy_apply",
                status=JobStatus.DISCOVERED.value,
            )
            session.add(job)
            session.flush()
        if job.company_id is None and (job.company_name or "").strip():
            comp = get_or_create_company(session, user_id, job.company_name)
            job.company_id = comp.id

        try:
            spec = await engine.inspect_apply_flow(payload.url)
            if spec.already_applied:
                job.application_source = ApplicationSource.ALREADY_APPLIED_EXTERNAL.value
                if job.status in (
                    JobStatus.DISCOVERED.value,
                    JobStatus.OPEN.value,
                    JobStatus.NEEDS_HUMAN_INPUT.value,
                ):
                    transition_job_status(
                        session,
                        job,
                        JobStatus.APPLIED,
                        reason=spec.notes or "Already applied on LinkedIn",
                        actor=user_id,
                    )
                session.commit()
                return {
                    "job_id": job.id,
                    "external_job_id": job_id_ext,
                    "status": job.status,
                    "application_source": job.application_source,
                    "already_applied": True,
                    "is_easy_apply": False,
                    "fields_count": 0,
                    "detail": spec.notes or "Bu ilana LinkedIn üzerinden daha önce başvurulmuş.",
                }

            if not spec.is_easy_apply:
                job.apply_type = "external"
                if job.status == JobStatus.DISCOVERED.value:
                    transition_job_status(
                        session,
                        job,
                        JobStatus.OPEN,
                        reason="External application detected via single URL",
                        actor=user_id,
                    )
                session.commit()
                return {
                    "job_id": job.id,
                    "external_job_id": job_id_ext,
                    "status": job.status,
                    "application_source": job.application_source,
                    "already_applied": False,
                    "is_easy_apply": False,
                    "fields_count": 0,
                    "detail": spec.notes or "Kolay Başvuru butonu bulunamadı.",
                }

            if job.status == JobStatus.DISCOVERED.value:
                transition_job_status(
                    session,
                    job,
                    JobStatus.OPEN,
                    reason="Single URL inspection",
                    actor=user_id,
                )

            if payload.dry_run:
                session.commit()
                return {
                    "job_id": job.id,
                    "external_job_id": job_id_ext,
                    "status": job.status,
                    "application_source": job.application_source,
                    "already_applied": False,
                    "is_easy_apply": True,
                    "fields_count": len(spec.fields),
                    "detail": f"Test tamamlandı ({len(spec.fields)} alan, {spec.total_steps} adım).",
                }

            if job.status in (
                JobStatus.DISCOVERED.value,
                JobStatus.OPEN.value,
                JobStatus.NEEDS_HUMAN_INPUT.value,
            ):
                transition_job_status(
                    session,
                    job,
                    JobStatus.APPLYING,
                    reason="Single URL submit dispatch",
                    actor=user_id,
                )
            apply_res = await engine.submit_easy_apply(
                payload.url, FormAnswers(job_url=payload.url, answers={}, dry_run=False)
            )
            if apply_res.status in ("submitted", "dry_run"):
                job.application_source = ApplicationSource.APPLIED_BY_APP.value
                if job.status == JobStatus.APPLYING.value:
                    transition_job_status(
                        session,
                        job,
                        JobStatus.APPLIED,
                        reason=apply_res.message,
                        actor=user_id,
                    )
            else:
                if job.status == JobStatus.APPLYING.value:
                    transition_job_status(
                        session,
                        job,
                        JobStatus.FAILED,
                        reason=apply_res.message,
                        actor=user_id,
                    )
            session.commit()
            return {
                "job_id": job.id,
                "external_job_id": job_id_ext,
                "status": job.status,
                "application_source": job.application_source,
                "already_applied": False,
                "is_easy_apply": True,
                "fields_count": len(spec.fields),
                "detail": apply_res.message,
            }
        except HTTPException:
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(
                status_code=500, detail=t("backend.scan.failed", get_request_lang(request), error=str(exc))
            ) from exc
        finally:
            if hasattr(engine, "close"):
                try:
                    await engine.close()
                except Exception:
                    pass

    @app.post("/api/jobs/{job_id}/skip")
    async def skip_job(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        transition_job_status(
            session,
            job,
            JobStatus.SKIPPED_BY_USER,
            reason="Skipped via Web Panel",
            actor=user_id,
            commit=True,
        )
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "status": job.status, "action": "skipped"},
            user_id=user_id,
        )
        return {"job_id": job.id, "status": job.status}

    @app.post("/api/jobs/{job_id}/unskip")
    async def unskip_job(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.status != JobStatus.SKIPPED_BY_USER.value:
            raise HTTPException(
                status_code=409,
                detail="Only skipped jobs can be restored.",
            )
        transition_job_status(
            session,
            job,
            JobStatus.OPEN,
            reason="Unskipped via Web Panel",
            actor=user_id,
            commit=True,
        )
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "status": job.status, "action": "unskipped"},
            user_id=user_id,
        )
        return {"job_id": job.id, "status": job.status}

    @app.post("/api/jobs/{job_id}/answer")
    async def answer_job_fields(
        job_id: int,
        payload: AnswerFieldsRequest,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")

        saved_keys: list[str] = []
        for field_id, ans in payload.answers.items():
            label = payload.labels.get(field_id) or field_id
            row = save_qa_memory(session, user_id, label, ans)
            saved_keys.append(row.question_key)

        app_row = session.scalars(
            select(Application)
            .where(Application.job_id == job.id)
            .order_by(Application.id.desc())
        ).first()
        if app_row is not None:
            snap = dict(app_row.form_snapshot or {})
            answers_obj = dict(snap.get("answers") or {})
            inner_answers = dict(answers_obj.get("answers") or {})
            inner_answers.update(payload.answers)
            answers_obj["answers"] = inner_answers
            snap["answers"] = answers_obj
            snap["needs_human_input"] = False
            snap["unanswered_fields"] = []
            app_row.form_snapshot = snap

        if job.status == JobStatus.NEEDS_HUMAN_INPUT.value:
            transition_job_status(
                session,
                job,
                JobStatus.OPEN,
                reason="Human input provided via Web Panel",
                actor=user_id,
            )

        session.commit()
        get_event_bus().publish(
            "job_updated",
            {"job_id": job.id, "status": job.status, "action": "answered"},
            user_id=user_id,
        )
        return {
            "job_id": job.id,
            "status": job.status,
            "saved_qa_keys": saved_keys,
        }

    @app.get("/api/jobs/{job_id}/transitions")
    async def list_job_transitions(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        rows = session.scalars(
            select(StateTransition)
            .where(StateTransition.job_id == job_id, StateTransition.user_id == user_id)
            .order_by(StateTransition.id.asc())
        ).all()
        return {
            "job_id": job_id,
            "transitions": [
                {
                    "id": t.id,
                    "from_status": t.from_status,
                    "to_status": t.to_status,
                    "reason": t.reason,
                    "actor": t.actor,
                    "created_at": t.created_at.isoformat() if t.created_at else None,
                }
                for t in rows
            ],
        }

    @app.get("/api/qa-memory")
    async def list_qa_memory(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        rows = session.scalars(
            select(QAMemory)
            .where(QAMemory.user_id == user_id)
            .order_by(QAMemory.updated_at.desc())
        ).all()
        return {
            "items": [
                {
                    "id": q.id,
                    "question_key": q.question_key,
                    "question_label": q.question_label,
                    "answer": q.answer,
                    "usage_count": q.usage_count,
                    "updated_at": q.updated_at.isoformat() if q.updated_at else None,
                }
                for q in rows
            ]
        }

    @app.delete("/api/qa-memory/{memory_id}")
    async def delete_qa_memory(
        memory_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        row = session.get(QAMemory, memory_id)
        if row is None or row.user_id != user_id:
            raise HTTPException(status_code=404, detail="Q&A memory entry not found.")
        session.delete(row)
        session.commit()
        return {"deleted": True, "id": memory_id}

    @app.get("/api/scan/runs")
    async def list_scan_runs(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        rows = session.scalars(
            select(ScanRun)
            .where(ScanRun.user_id == user_id)
            .order_by(ScanRun.id.desc())
            .limit(20)
        ).all()
        return {
            "runs": [
                {
                    "id": r.id,
                    "source": r.source,
                    "status": r.status,
                    "jobs_found": r.jobs_found,
                    "jobs_new": r.jobs_new,
                    "error_message": r.error_message,
                    "started_at": r.started_at.isoformat() if r.started_at else None,
                    "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                }
                for r in rows
            ]
        }

    @app.get("/api/scan/live")
    async def get_scan_live(
        user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        return get_scan_tracker().get_live_dict(user_id)

    @app.post("/api/scan/cancel")
    async def cancel_scan(
        user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        requested = get_scan_tracker().request_cancel(user_id)
        return {"status": "cancelling" if requested else "idle"}

    @app.get("/api/scan/runs/{run_id}/events")
    async def get_scan_run_events(
        run_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        run_row = session.scalars(
            select(ScanRun).where(
                ScanRun.id == run_id,
                ScanRun.user_id == user_id,
            )
        ).first()
        if run_row is None:
            raise HTTPException(status_code=404, detail="Scan run not found.")

        live = get_scan_tracker().get_live_dict(user_id)
        if live.get("run_id") == run_id and live.get("status") == "running":
            return live

        persisted = load_run_events(run_id)
        if persisted is not None:
            return persisted

        return {
            "user_id": user_id,
            "run_id": run_id,
            "status": run_row.status,
            "stage": run_row.status,
            "error_message": run_row.error_message,
            "started_at": run_row.started_at.isoformat() if run_row.started_at else None,
            "finished_at": run_row.finished_at.isoformat() if run_row.finished_at else None,
            "events": [],
        }

    @app.get("/api/notifications")
    async def list_notifications(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        rows = session.scalars(
            select(Notification)
            .where(Notification.user_id == user_id)
            .order_by(Notification.id.desc())
        ).all()
        return {
            "notifications": [
                {
                    "id": n.id,
                    "job_id": n.job_id,
                    "channel": n.channel,
                    "title": n.title,
                    "message": n.message,
                    "is_read": n.is_read,
                    "created_at": n.created_at.isoformat() if n.created_at else None,
                }
                for n in rows
            ]
        }

    @app.post("/api/notifications/{notif_id}/read")
    async def mark_notification_read(
        notif_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        notif = session.get(Notification, notif_id)
        if notif is None or notif.user_id != user_id:
            raise HTTPException(status_code=404, detail="Notification not found.")
        notif.is_read = True
        notif.read_at = utcnow()
        session.commit()
        return {"id": notif.id, "is_read": notif.is_read}

    @app.get("/api/companies/blacklist")
    async def list_blacklist(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        rows = session.scalars(
            select(Company).where(
                Company.user_id == user_id,
                Company.is_blacklisted.is_(True),
            )
        ).all()
        return {
            "companies": [{"id": c.id, "name": c.name, "notes": c.notes} for c in rows]
        }

    @app.post("/api/companies/blacklist")
    async def add_blacklist(
        payload: BlacklistRequest,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        comp = get_or_create_company(session, user_id, payload.name)
        set_company_list_status(comp, "blacklist")
        comp.notes = payload.notes or "blacklisted"
        session.commit()
        return {
            "id": comp.id,
            "name": comp.name,
            "list_status": comp.list_status,
            "is_blacklisted": comp.is_blacklisted,
            "is_whitelisted": comp.is_whitelisted,
        }

    @app.get("/api/companies")
    async def list_companies(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        rows = session.scalars(
            select(Company)
            .where(Company.user_id == user_id)
            .order_by(Company.name.asc())
        ).all()
        return {
            "companies": [
                {
                    "id": c.id,
                    "name": c.name,
                    "list_status": c.list_status,
                    "is_blacklisted": c.is_blacklisted,
                    "is_whitelisted": c.is_whitelisted,
                    "enrichment_status": c.enrichment_status,
                    "linkedin_url": c.linkedin_url,
                    "logo_url": c.logo_url,
                    "company_profile_json": c.company_profile_json,
                    "notes": c.notes,
                    "ai_score": c.ai_score,
                    "ai_confidence": c.ai_confidence,
                    "ai_score_breakdown_json": c.ai_score_breakdown_json,
                }
                for c in rows
            ]
        }

    @app.post("/api/companies/enrich")
    async def enrich_companies_endpoint(
        request: Request,
        payload: EnrichCompaniesRequest | None = None,
        user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        settings = get_settings()
        factory = _get_cached_session_factory(settings.database_url)
        engine_fn = request.app.dependency_overrides.get(get_engine_dep, get_engine_dep)
        llm_fn = lambda: _resolve_task_llm(request, "company_qualifier")
        enriched = await get_browser_coordinator().run_exclusive(
            "company_enrich",
            "Enrich company profiles",
            lambda: enrich_pending_companies(
                factory,
                user_id,
                engine_fn,
                llm_factory=llm_fn,
                company_ids=payload.company_ids if payload else None,
            ),
            user_id=user_id,
        )
        get_event_bus().publish(
            "company_updated",
            {"enriched": enriched},
            user_id=user_id,
        )
        return {"enriched": enriched}

    @app.post("/api/companies/whitelist")
    async def add_whitelist(
        payload: BlacklistRequest,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        comp = get_or_create_company(session, user_id, payload.name)
        set_company_list_status(comp, "whitelist")
        notes_val = "" if payload.notes == "blacklisted" else payload.notes
        if notes_val:
            comp.notes = notes_val
        elif not comp.notes:
            comp.notes = "whitelisted"
        session.commit()
        return {
            "id": comp.id,
            "name": comp.name,
            "list_status": comp.list_status,
            "is_blacklisted": comp.is_blacklisted,
            "is_whitelisted": comp.is_whitelisted,
        }

    @app.patch("/api/companies/{company_id}")
    async def update_company(
        company_id: int,
        payload: CompanyUpdateRequest,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        comp = session.get(Company, company_id)
        if comp is None or comp.user_id != user_id:
            raise HTTPException(status_code=404, detail="Company not found.")
        if payload.list_status is not None:
            set_company_list_status(comp, payload.list_status)
        elif payload.is_blacklisted is not None or payload.is_whitelisted is not None:
            if payload.is_blacklisted is True:
                set_company_list_status(comp, "blacklist")
            elif payload.is_whitelisted is True:
                set_company_list_status(comp, "whitelist")
            elif (
                payload.is_blacklisted is False
                and comp.is_blacklisted
                and payload.is_whitelisted is not True
            ) or (
                payload.is_whitelisted is False
                and comp.is_whitelisted
                and payload.is_blacklisted is not True
            ):
                set_company_list_status(comp, "neutral")
        if payload.notes is not None:
            comp.notes = payload.notes
        session.commit()
        get_event_bus().publish(
            "company_updated",
            {"company_id": comp.id, "list_status": comp.list_status},
            user_id=user_id,
        )
        return {
            "id": comp.id,
            "name": comp.name,
            "list_status": comp.list_status,
            "is_blacklisted": comp.is_blacklisted,
            "is_whitelisted": comp.is_whitelisted,
            "company_profile_json": comp.company_profile_json,
            "notes": comp.notes,
        }

    @app.get("/api/companies/policy")
    async def get_company_policy(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        policy = session.scalars(
            select(CompanyPolicy).where(CompanyPolicy.user_id == user_id)
        ).first()
        if policy is None:
            return {
                "user_id": user_id,
                "filter_mode": "blacklist_only",
                "whitelist_prompt": "",
                "blacklist_prompt": "",
                "auto_add": False,
            }
        return {
            "user_id": policy.user_id,
            "filter_mode": policy.filter_mode,
            "whitelist_prompt": policy.whitelist_prompt or "",
            "blacklist_prompt": policy.blacklist_prompt or "",
            "auto_add": policy.auto_add,
        }

    @app.put("/api/companies/policy")
    async def upsert_company_policy(
        payload: CompanyPolicyRequest,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        policy = session.scalars(
            select(CompanyPolicy).where(CompanyPolicy.user_id == user_id)
        ).first()
        if policy is None:
            policy = CompanyPolicy(
                user_id=user_id,
                filter_mode=payload.filter_mode,
                whitelist_prompt=payload.whitelist_prompt,
                blacklist_prompt=payload.blacklist_prompt,
                auto_add=payload.auto_add,
            )
            session.add(policy)
        else:
            policy.filter_mode = payload.filter_mode
            policy.whitelist_prompt = payload.whitelist_prompt
            policy.blacklist_prompt = payload.blacklist_prompt
            policy.auto_add = payload.auto_add
        session.commit()
        return {
            "user_id": policy.user_id,
            "filter_mode": policy.filter_mode,
            "whitelist_prompt": policy.whitelist_prompt or "",
            "blacklist_prompt": policy.blacklist_prompt or "",
            "auto_add": policy.auto_add,
        }

    @app.post("/api/companies/qualify")
    async def qualify_company_endpoint(
        payload: CompanyQualifyRequest,
        request: Request,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        lang = get_request_lang(request)
        company_name = (payload.company_name or "").strip()
        if not company_name:
            raise HTTPException(
                status_code=422,
                detail=t("ui.settings.ai_test_enter_company", lang),
            )
        llm = _resolve_task_llm(request, "company_qualifier")
        policy = session.scalars(
            select(CompanyPolicy).where(CompanyPolicy.user_id == user_id)
        ).first()
        try:
            result = await CompanyQualifier(llm, summary_lang=lang).qualify_company(
                session,
                company_name,
                payload.context_text,
                policy=policy,
                user_id=user_id,
                commit=True,
            )
        except LLMError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=t("backend.cv.llm_unavailable", lang, error=str(exc)),
            ) from exc
        provider_label = llm.__class__.__name__.replace("Provider", "").lower()
        if provider_label == "openaicompatible":
            provider_label = "openai_compatible"
        used_config = {
            "provider": provider_label,
            "model": str(getattr(llm, "model", "") or ""),
            "thinking_level": str(getattr(llm, "thinking_level", "default") or "default"),
            "web_search": bool(getattr(llm, "web_search", False)),
        }
        return {**result.model_dump(mode="json"), "used_config": used_config}

    _bg_scan_tasks: set[asyncio.Task[Any]] = set()

    @app.post("/api/scan/trigger")
    async def trigger_scan(
        payload: ScanTriggerRequest,
        request: Request,
        background_tasks: BackgroundTasks,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        engine: JobSourceEngine = Depends(get_engine_dep),
    ) -> dict[str, Any]:
        tracker = get_scan_tracker()
        if payload.async_mode and tracker.is_running(user_id):
            if hasattr(engine, "close"):
                try:
                    await engine.close()
                except Exception:
                    pass
            raise HTTPException(
                status_code=409, detail="A scan is already running."
            )

        llm = _resolve_task_llm(request, "match")
        try:
            company_llm = _resolve_task_llm(request, "company_qualifier")
        except HTTPException:
            company_llm = llm
        settings = get_settings()
        criteria = SearchCriteria(
            keywords=payload.keywords,
            location=payload.location,
            limit=payload.limit,
            easy_apply_only=payload.easy_apply_only,
            remote_only=payload.remote_only,
            work_types=payload.work_types,
            job_types=payload.job_types,
            posted_within_days=payload.posted_within_days,
            experience_levels=payload.experience_levels,
            sort_by=payload.sort_by,
        )
        scan_mode = (
            payload.mode
            if payload.mode in {"semi_auto", "full_auto"}
            else settings.application_mode
        )
        if scan_mode == "full_auto":
            if hasattr(engine, "close"):
                try:
                    await engine.close()
                except Exception:
                    pass
            raise HTTPException(
                status_code=422,
                detail="Full-Auto mode is disabled until Assisted Apply and rate limiting are complete.",
            )

        if payload.async_mode:
            factory = _get_cached_session_factory(settings.database_url)
            tracker.start_run(user_id, step="Starting background scan...")
            has_engine_override = get_engine_dep in request.app.dependency_overrides

            async def _run_bg_scan() -> None:
                try:
                    async def _do_scan() -> None:
                        with factory() as bg_session:
                            orch = ScanOrchestrator(
                                bg_session,
                                engine,
                                llm,
                                company_llm=company_llm,
                                min_match_score=payload.min_score,
                                mode=scan_mode,  # type: ignore[arg-type]
                                dry_run=settings.dry_run,
                                user_id=user_id,
                                tracker=tracker,
                                session_factory=factory,
                            )
                            await orch.run_scan(criteria)

                    await get_browser_coordinator().run_exclusive(
                        "scan",
                        f"Scan: {payload.keywords or 'LinkedIn'}",
                        _do_scan,
                        user_id=user_id,
                    )
                    if not has_engine_override:
                        try:
                            await get_browser_coordinator().run_exclusive(
                                "company_enrich",
                                "Enrich company profiles",
                                lambda: enrich_pending_companies(
                                    factory,
                                    user_id,
                                    get_engine_dep,
                                    lambda: _resolve_task_llm(request, "company_qualifier"),
                                ),
                                user_id=user_id,
                            )
                            get_event_bus().publish(
                                "company_updated",
                                {"action": "post_scan_enrich"},
                                user_id=user_id,
                            )
                        except Exception:
                            logger.exception("Post-scan company enrichment failed")
                except Exception as exc:
                    logger.exception("Background scan failed for user %s", user_id)
                    if tracker.is_running(user_id):
                        tracker.finish(
                            user_id, status="failed", error_message=str(exc)
                        )
                finally:
                    if tracker.is_running(user_id):
                        tracker.finish(
                            user_id,
                            status="failed",
                            error_message="Background scan terminated unexpectedly.",
                        )
                    if hasattr(engine, "close"):
                        try:
                            await engine.close()
                        except Exception:
                            pass

            task = asyncio.create_task(_run_bg_scan())
            _bg_scan_tasks.add(task)
            task.add_done_callback(_bg_scan_tasks.discard)
            return {
                "status": "started",
                "async": True,
                "run_id": tracker.get_live_dict(user_id).get("run_id"),
            }

        try:
            async def _run_sync_scan() -> Any:
                orch = ScanOrchestrator(
                    session,
                    engine,
                    llm,
                    company_llm=company_llm,
                    min_match_score=payload.min_score,
                    mode=scan_mode,  # type: ignore[arg-type]
                    dry_run=settings.dry_run,
                    user_id=user_id,
                    tracker=tracker,
                )
                return await orch.run_scan(criteria)

            summary = await get_browser_coordinator().run_exclusive(
                "scan",
                f"Scan: {payload.keywords or 'LinkedIn'}",
                _run_sync_scan,
                user_id=user_id,
            )
            if get_engine_dep not in request.app.dependency_overrides:
                factory = _get_cached_session_factory(settings.database_url)
                background_tasks.add_task(
                    enrich_pending_companies,
                    factory,
                    user_id,
                    get_engine_dep,
                    lambda: _resolve_task_llm(request, "company_qualifier"),
                )
            return summary.model_dump(mode="json")
        except HTTPException:
            raise
        except Exception as exc:
            session.rollback()
            if tracker.is_running(user_id):
                tracker.finish(user_id, status="failed", error_message=str(exc))
            raise HTTPException(
                status_code=500, detail=t("backend.scan.failed", get_request_lang(request), error=str(exc))
            ) from exc
        finally:
            if hasattr(engine, "close"):
                try:
                    await engine.close()
                except Exception:
                    pass

    return app


app = create_app()
