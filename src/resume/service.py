"""Database persistence helpers for candidate profiles and resume versions."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import CandidateProfile, ResumeVersion
from src.resume.naming import suggest_resume_name
from src.resume.schemas import CanonicalResume
from src.resume.template_tailor import get_pdf_page_count


def upsert_candidate_profile(
    session: Session,
    canonical: CanonicalResume,
    *,
    raw_cv_path: str | None = None,
    user_id: str = "default_user",
    is_confirmed: bool = False,
    commit: bool = True,
) -> CandidateProfile:
    """Create or update the CandidateProfile for `user_id`."""
    stmt = (
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user_id)
        .order_by(CandidateProfile.id.asc())
    )
    profile = session.scalars(stmt).first()

    payload = canonical.model_dump()
    if profile is None:
        profile = CandidateProfile(
            user_id=user_id,
            full_name=canonical.full_name,
            email=canonical.email or None,
            phone=canonical.phone or None,
            location=canonical.location or None,
            raw_cv_path=raw_cv_path,
            parsed_resume_json=payload,
            is_confirmed=is_confirmed,
        )
        session.add(profile)
    else:
        profile.full_name = canonical.full_name
        profile.email = canonical.email or None
        profile.phone = canonical.phone or None
        profile.location = canonical.location or None
        if raw_cv_path is not None:
            profile.raw_cv_path = raw_cv_path
        profile.parsed_resume_json = payload
        profile.is_confirmed = is_confirmed

    session.flush()
    if commit:
        session.commit()
    return profile


def confirm_candidate_profile(
    session: Session,
    *,
    user_id: str = "default_user",
    overrides: dict[str, Any] | None = None,
    resume_name: str | None = None,
    pdf_path: str | None = None,
    source_file_path: str | None = None,
    page_count: int | None = None,
    commit: bool = True,
) -> tuple[CandidateProfile, ResumeVersion]:
    """Confirm the candidate profile and create an initial base ResumeVersion."""
    stmt = (
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user_id)
        .order_by(CandidateProfile.id.asc())
    )
    profile = session.scalars(stmt).first()
    if profile is None:
        raise ValueError(f"No CandidateProfile found for user_id={user_id!r}.")

    merged = dict(profile.parsed_resume_json or {})
    if overrides:
        merged.update(overrides)

    canonical = CanonicalResume.model_validate(merged)
    profile.full_name = canonical.full_name
    profile.email = canonical.email or None
    profile.phone = canonical.phone or None
    profile.location = canonical.location or None
    profile.parsed_resume_json = canonical.model_dump()
    profile.is_confirmed = True

    existing_names = list(
        session.scalars(
            select(ResumeVersion.name).where(ResumeVersion.user_id == user_id)
        ).all()
    )
    resolved_name = resume_name or suggest_resume_name(
        canonical, profile.raw_cv_path, existing_names
    )
    resolved_source = source_file_path or profile.raw_cv_path
    resolved_pages = page_count
    if resolved_pages is None and resolved_source:
        src_p = Path(resolved_source)
        if src_p.is_file() and src_p.suffix.lower() == ".pdf":
            try:
                resolved_pages = get_pdf_page_count(src_p.read_bytes())
            except Exception:
                pass

    resume_version = ResumeVersion(
        user_id=user_id,
        candidate_profile_id=profile.id,
        name=resolved_name,
        is_tailored=False,
        content_json=profile.parsed_resume_json,
        pdf_path=pdf_path or profile.raw_cv_path,
        source_file_path=resolved_source,
        page_count=resolved_pages,
    )
    session.add(resume_version)
    session.flush()
    if commit:
        session.commit()
    return profile, resume_version
