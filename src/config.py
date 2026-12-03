"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


class AppSettings(BaseModel):
    """Runtime settings for JobFlow AI."""

    database_url: str = "sqlite:///./data/app.db"
    deployment_mode: Literal["local", "self_hosted_remote", "hosted_saas"] = "local"
    auth_mode: Literal["none", "local_jwt", "supabase"] = "none"
    storage_backend: Literal["local", "supabase"] = "local"
    storage_local_dir: str = "./data/files"

    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = Field(default=1440, ge=1)

    active_hours_start: str = "08:00"
    active_hours_end: str = "22:00"
    daily_apply_limit: int = Field(default=15, ge=1)
    default_ui_lang: str = "en"
    preferred_summary_lang: str = "en"
    scheduler_enabled: bool = False
    scan_interval_minutes: int = Field(default=120, ge=1)

    dry_run: bool = True
    headless: bool = False
    browser_profile_dir: str = "browser_profile"

    llm_provider: str = "gemini"
    llm_model: str = "gemini-3.5-flash"
    llm_fallback_model: str = ""


def get_settings() -> AppSettings:
    """Load AppSettings from environment variables (and .env if present)."""
    load_dotenv()
    return AppSettings(
        database_url=os.getenv("DATABASE_URL") or "sqlite:///./data/app.db",
        deployment_mode=(os.getenv("DEPLOYMENT_MODE") or "local").strip().lower(),  # type: ignore[arg-type]
        auth_mode=(os.getenv("AUTH_MODE") or "none").strip().lower(),  # type: ignore[arg-type]
        storage_backend=(os.getenv("STORAGE_BACKEND") or "local").strip().lower(),  # type: ignore[arg-type]
        storage_local_dir=os.getenv("STORAGE_LOCAL_DIR") or "./data/files",
        jwt_secret=os.getenv("JWT_SECRET") or "change-me-in-production",
        jwt_algorithm=os.getenv("JWT_ALGORITHM") or "HS256",
        jwt_expire_minutes=_parse_int(os.getenv("JWT_EXPIRE_MINUTES"), 1440),
        active_hours_start=os.getenv("ACTIVE_HOURS_START") or "08:00",
        active_hours_end=os.getenv("ACTIVE_HOURS_END") or "22:00",
        daily_apply_limit=_parse_int(os.getenv("DAILY_APPLY_LIMIT"), 15),
        default_ui_lang=(os.getenv("DEFAULT_UI_LANG") or "en").strip().lower(),
        preferred_summary_lang=(os.getenv("PREFERRED_SUMMARY_LANG") or "en").strip().lower(),
        scheduler_enabled=_parse_bool(os.getenv("SCHEDULER_ENABLED"), False),
        scan_interval_minutes=_parse_int(os.getenv("SCAN_INTERVAL_MINUTES"), 120),
        dry_run=_parse_bool(os.getenv("DRY_RUN"), True),
        headless=_parse_bool(os.getenv("HEADLESS"), False),
        browser_profile_dir=os.getenv("LINKEDIN_BROWSER_PROFILE_DIR") or "browser_profile",
        llm_provider=(os.getenv("LLM_PROVIDER") or "gemini").strip().lower(),
        llm_model=os.getenv("LLM_MODEL") or "gemini-3.5-flash",
        llm_fallback_model=(os.getenv("LLM_FALLBACK_MODEL") or "").strip(),
    )
