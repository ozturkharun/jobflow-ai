"""FastAPI Web Panel for JobFlow AI."""

from __future__ import annotations

from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Generator
import uuid

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.apply.qa_memory import save_qa_memory
from src.auth.dependencies import get_current_user
from src.auth.security import create_access_token, hash_password, verify_password
from src.config import get_settings
from src.core.models import SearchCriteria
from src.db.base import Base, utcnow
from src.db.models import (
    Application,
    CandidateProfile,
    Company,
    Job,
    JobEvaluation,
    Notification,
    UserAccount,
)
from src.db.session import create_db_engine, get_session_factory
from src.engines.linkedin_playwright import LinkedInPlaywrightEngine
from src.llm.base import LLMError, LLMProvider
from src.llm.factory import get_llm_provider
from src.orchestrator import ScanOrchestrator
from src.resume.parser import extract_resume_text, parse_resume_to_canonical
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile
from src.resume.tailor import tailor_resume_for_job
from src.storage import get_storage_backend
from src.storage.base import StorageBackend
from src.workflow.state_machine import JobStatus, transition_job_status

_STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


def get_db_session() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session configured from AppSettings."""
    settings = get_settings()
    engine = create_db_engine(settings.database_url)
    Base.metadata.create_all(bind=engine)
    factory = get_session_factory(engine)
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


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=6)
    full_name: str = ""


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


class ConfirmCVRequest(BaseModel):
    overrides: dict[str, Any] | None = None


class AnswerFieldsRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    labels: dict[str, str] = Field(default_factory=dict)


class BlacklistRequest(BaseModel):
    name: str = Field(..., min_length=1)
    notes: str = "blacklisted"


class ScanTriggerRequest(BaseModel):
    keywords: str = Field(..., min_length=1)
    location: str = ""
    limit: int = Field(default=10, ge=1, le=50)
    easy_apply_only: bool = False
    remote_only: bool = False
    mode: str = "semi_auto"
    min_score: int = Field(default=60, ge=0, le=100)


def create_app() -> FastAPI:
    """Create and configure the JobFlow AI FastAPI application."""
    app = FastAPI(title="JobFlow AI Web Panel", version="0.3.0")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        if _STATIC_INDEX.exists():
            return _STATIC_INDEX.read_text(encoding="utf-8")
        return "<h1>JobFlow AI Web Panel</h1>"

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        settings = get_settings()
        return {
            "status": "ok",
            "auth_mode": settings.auth_mode,
            "deployment_mode": settings.deployment_mode,
            "dry_run": settings.dry_run,
        }

    @app.get("/api/settings")
    async def read_settings(
        _user_id: str = Depends(get_current_user),
    ) -> dict[str, Any]:
        settings = get_settings()
        return {
            "deployment_mode": settings.deployment_mode,
            "auth_mode": settings.auth_mode,
            "storage_backend": settings.storage_backend,
            "active_hours_start": settings.active_hours_start,
            "active_hours_end": settings.active_hours_end,
            "daily_apply_limit": settings.daily_apply_limit,
            "preferred_summary_lang": settings.preferred_summary_lang,
            "dry_run": settings.dry_run,
            "llm_provider": settings.llm_provider,
            "llm_model": settings.llm_model,
        }

    @app.post("/api/auth/register")
    async def register(
        payload: RegisterRequest,
        session: Session = Depends(get_db_session),
    ) -> dict[str, str]:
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
        token = create_access_token(user.user_id)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user_id": user.user_id,
        }

    @app.post("/api/auth/login")
    async def login(
        payload: LoginRequest,
        session: Session = Depends(get_db_session),
    ) -> dict[str, str]:
        user = session.scalars(
            select(UserAccount).where(UserAccount.email == payload.email.lower())
        ).first()
        if user is None or not verify_password(payload.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password.",
            )
        token = create_access_token(user.user_id)
        return {
            "access_token": token,
            "token_type": "bearer",
            "user_id": user.user_id,
        }

    @app.get("/api/auth/me")
    async def me(user_id: str = Depends(get_current_user)) -> dict[str, str]:
        return {"user_id": user_id}

    @app.get("/api/cv/status")
    async def cv_status(
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        profile = session.scalars(
            select(CandidateProfile)
            .where(CandidateProfile.user_id == user_id)
            .order_by(CandidateProfile.id.asc())
        ).first()
        if profile is None:
            return {"has_profile": False, "is_confirmed": False}
        return {
            "has_profile": True,
            "profile_id": profile.id,
            "is_confirmed": profile.is_confirmed,
            "full_name": profile.full_name,
            "email": profile.email,
            "phone": profile.phone,
            "location": profile.location,
            "parsed_resume_json": profile.parsed_resume_json,
        }

    @app.post("/api/cv/upload")
    async def cv_upload(
        file: UploadFile = File(...),
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        llm: LLMProvider = Depends(get_llm_dep),
    ) -> dict[str, Any]:
        suffix = Path(file.filename or "resume.txt").suffix or ".txt"
        raw_bytes = await file.read()
        with NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(raw_bytes)
            tmp_path = Path(tmp.name)
        try:
            text = extract_resume_text(tmp_path)
            canonical = await parse_resume_to_canonical(text, llm)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"LLM API anahtarı yapılandırılmamış veya ulaşılamıyor: {exc}",
            ) from exc
        finally:
            tmp_path.unlink(missing_ok=True)
        profile = upsert_candidate_profile(
            session,
            canonical,
            raw_cv_path=file.filename or "uploaded_cv",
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
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        llm: LLMProvider = Depends(get_llm_dep),
        storage: StorageBackend = Depends(get_storage_dep),
    ) -> dict[str, Any]:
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

    @app.get("/api/jobs")
    async def list_jobs(
        status_filter: str | None = Query(default=None, alias="status"),
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        stmt = select(Job).where(Job.user_id == user_id)
        if status_filter:
            stmt = stmt.where(Job.status == status_filter)
        jobs = session.scalars(stmt.order_by(Job.id.desc())).all()
        items = []
        for job in jobs:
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
            items.append(
                {
                    "id": job.id,
                    "external_job_id": job.external_job_id,
                    "source": job.source,
                    "title": job.title,
                    "company_name": job.company_name,
                    "location": job.location,
                    "url": job.url,
                    "apply_type": job.apply_type,
                    "status": job.status,
                    "score": latest_eval.score if latest_eval else None,
                    "reasoning": latest_eval.reasoning if latest_eval else "",
                    "form_snapshot": latest_app.form_snapshot if latest_app else None,
                }
            )
        return {"count": len(items), "jobs": items}

    @app.post("/api/jobs/{job_id}/approve")
    async def approve_job(
        job_id: int,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
    ) -> dict[str, Any]:
        job = session.get(Job, job_id)
        if job is None or job.user_id != user_id:
            raise HTTPException(status_code=404, detail="Job not found.")
        if job.status != JobStatus.AWAITING_APPROVAL.value:
            raise HTTPException(
                status_code=409,
                detail=f"Job status is {job.status}, expected AWAITING_APPROVAL.",
            )

        settings = get_settings()
        transition_job_status(
            session, job, JobStatus.APPLYING, reason="Approved via Web Panel", actor=user_id
        )
        app_row = session.scalars(
            select(Application)
            .where(Application.job_id == job.id)
            .order_by(Application.id.desc())
        ).first()
        if app_row is not None:
            app_row.status = "dry_run" if settings.dry_run else "submitted"
            app_row.dry_run = settings.dry_run
            app_row.submitted_at = utcnow()
        transition_job_status(
            session,
            job,
            JobStatus.APPLIED,
            reason="Dry-run approved" if settings.dry_run else "Submitted",
            actor=user_id,
            commit=True,
        )
        return {"job_id": job.id, "status": job.status, "dry_run": settings.dry_run}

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
                JobStatus.AWAITING_APPROVAL,
                reason="Human input provided via Web Panel",
                actor=user_id,
            )

        session.commit()
        return {
            "job_id": job.id,
            "status": job.status,
            "saved_qa_keys": saved_keys,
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
        comp = Company(
            user_id=user_id,
            name=payload.name.strip(),
            is_blacklisted=True,
            notes=payload.notes or "blacklisted",
        )
        session.add(comp)
        session.commit()
        return {"id": comp.id, "name": comp.name, "is_blacklisted": comp.is_blacklisted}

    @app.post("/api/scan/trigger")
    async def trigger_scan(
        payload: ScanTriggerRequest,
        user_id: str = Depends(get_current_user),
        session: Session = Depends(get_db_session),
        llm: LLMProvider = Depends(get_llm_dep),
    ) -> dict[str, Any]:
        settings = get_settings()
        criteria = SearchCriteria(
            keywords=payload.keywords,
            location=payload.location,
            limit=payload.limit,
            easy_apply_only=payload.easy_apply_only,
            remote_only=payload.remote_only,
        )
        engine = LinkedInPlaywrightEngine(
            profile_dir=Path(settings.browser_profile_dir),
            headless=settings.headless,
            fetch_descriptions=True,
            allow_live_submit=not settings.dry_run,
        )
        async with engine:
            orch = ScanOrchestrator(
                session,
                engine,
                llm,
                min_match_score=payload.min_score,
                mode=payload.mode,  # type: ignore[arg-type]
                dry_run=settings.dry_run,
                user_id=user_id,
            )
            summary = await orch.run_scan(criteria)
            return summary.model_dump(mode="json")

    return app


app = create_app()
