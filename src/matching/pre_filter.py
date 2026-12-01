"""Rule-based zero-cost pre-filtering for discovered job postings."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.companies.qualifier import load_whitelisted_companies
from src.core.models import RawJobPosting
from src.db.models import Company, Job


class PreFilterConfig(BaseModel):
    """Configuration rules for zero-cost job pre-filtering."""

    filter_mode: Literal["blacklist_only", "whitelist_only", "auto_qualify"] = (
        "blacklist_only"
    )
    blacklisted_companies: list[str] = Field(default_factory=list)
    whitelisted_companies: list[str] = Field(default_factory=list)
    excluded_title_keywords: list[str] = Field(default_factory=list)
    required_work_types: list[str] = Field(default_factory=list)
    allowed_languages: list[str] = Field(default_factory=list)
    min_description_length: int = Field(default=0, ge=0)


class PreFilterResult(BaseModel):
    """Outcome of rule-based pre-filtering."""

    passed: bool
    reasons: list[str] = Field(default_factory=list)


def load_blacklisted_companies(
    session: Session, user_id: str = "default_user"
) -> set[str]:
    """Load blacklisted company names (lowercased) from the companies table."""
    stmt = select(Company).where(Company.user_id == user_id)
    companies = session.scalars(stmt).all()
    blocked: set[str] = set()
    for comp in companies:
        if comp.is_blacklisted or (comp.notes and "blacklist" in comp.notes.lower()):
            blocked.add(comp.name.strip().lower())
    return blocked


def _detect_basic_language(text: str) -> str | None:
    """Lightweight heuristic to distinguish Turkish vs English job descriptions."""
    if not text.strip():
        return None
    lower = text.lower()
    tr_chars = sum(lower.count(ch) for ch in ("ğ", "ü", "ş", "ı", "ö", "ç"))
    tr_words = sum(
        1 for w in ("ve", "ile", "için", "iş", "deneyim", "aranmaktadır") if f" {w} " in f" {lower} "
    )
    if tr_chars >= 3 or tr_words >= 2:
        return "tr"
    return "en"


def pre_filter_job(
    job: RawJobPosting | Job,
    config: PreFilterConfig | None = None,
    *,
    session: Session | None = None,
    user_id: str = "default_user",
) -> PreFilterResult:
    """Run zero-cost rule checks against a job posting."""
    cfg = config or PreFilterConfig()
    reasons: list[str] = []

    company_name = (
        job.company_name if isinstance(job, Job) else job.company
    ).strip()
    company_lower = company_name.lower()
    title_lower = job.title.lower()
    location_lower = job.location.lower()
    description = job.description or ""
    combined_lower = f"{title_lower}\n{location_lower}\n{description.lower()}"

    blocked = {c.strip().lower() for c in cfg.blacklisted_companies if c.strip()}
    whitelisted = {c.strip().lower() for c in cfg.whitelisted_companies if c.strip()}
    if session is not None:
        blocked |= load_blacklisted_companies(session, user_id=user_id)
        whitelisted |= load_whitelisted_companies(session, user_id=user_id)

    if company_lower and any(b in company_lower for b in blocked):
        reasons.append(f"Blacklisted company: {company_name}")
    elif cfg.filter_mode == "whitelist_only":
        if not company_lower or not any(w in company_lower for w in whitelisted):
            reasons.append(f"Company not in whitelist: {company_name or 'Unknown'}")

    for kw in cfg.excluded_title_keywords:
        kw_clean = kw.strip().lower()
        if kw_clean and kw_clean in title_lower:
            reasons.append(f"Excluded title keyword: {kw}")

    if cfg.required_work_types:
        if not any(
            wt.strip().lower() in combined_lower
            for wt in cfg.required_work_types
            if wt.strip()
        ):
            reasons.append(
                f"Missing required work type ({', '.join(cfg.required_work_types)})"
            )

    if cfg.min_description_length > 0 and len(description.strip()) < cfg.min_description_length:
        reasons.append(
            f"Description too short ({len(description.strip())} < {cfg.min_description_length})"
        )

    if cfg.allowed_languages:
        detected = _detect_basic_language(f"{job.title} {description}")
        allowed = {lang.strip().lower() for lang in cfg.allowed_languages if lang.strip()}
        if detected and detected not in allowed:
            reasons.append(f"Language '{detected}' not in allowed {sorted(allowed)}")

    return PreFilterResult(passed=len(reasons) == 0, reasons=reasons)
