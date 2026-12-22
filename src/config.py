"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from src.system_settings import load_system_runtime_settings


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_safe_bool(value: str | None, *, default: bool = True) -> bool:
    """Parse boolean env var safely: when default=True, only explicit falsy values turn it off."""
    if value is None or value.strip() == "":
        return default
    low = value.strip().lower()
    if default:
        return low not in {"0", "false", "no", "off"}
    return low in {"1", "true", "yes", "on"}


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
    application_mode: str = "semi_auto"
    headless: bool = False
    browser_profile_dir: str = "browser_profile"

    llm_provider: str = "gemini"
    llm_model: str = "gemini-3.5-flash"
    llm_fallback_model: str = ""


def get_settings() -> AppSettings:
    """Load AppSettings from environment variables overlaid with runtime settings."""
    load_dotenv()
    runtime_sys = load_system_runtime_settings()

    dry_run = (
        runtime_sys.dry_run
        if runtime_sys is not None
        else _parse_bool(os.getenv("DRY_RUN"), True)
    )
    application_mode = (
        runtime_sys.application_mode
        if runtime_sys is not None
        else (os.getenv("APPLICATION_MODE") or "semi_auto").strip().lower()
    )
    daily_apply_limit = (
        runtime_sys.daily_apply_limit
        if runtime_sys is not None
        else _parse_int(os.getenv("DAILY_APPLY_LIMIT"), 15)
    )
    active_hours_start = (
        runtime_sys.active_hours_start
        if runtime_sys is not None
        else (os.getenv("ACTIVE_HOURS_START") or "08:00")
    )
    active_hours_end = (
        runtime_sys.active_hours_end
        if runtime_sys is not None
        else (os.getenv("ACTIVE_HOURS_END") or "22:00")
    )
    scheduler_enabled = (
        runtime_sys.scheduler_enabled
        if runtime_sys is not None
        else _parse_bool(os.getenv("SCHEDULER_ENABLED"), False)
    )
    scan_interval_minutes = (
        runtime_sys.scan_interval_minutes
        if runtime_sys is not None
        else _parse_int(os.getenv("SCAN_INTERVAL_MINUTES"), 120)
    )

    return AppSettings(
        database_url=os.getenv("DATABASE_URL") or "sqlite:///./data/app.db",
        deployment_mode=(os.getenv("DEPLOYMENT_MODE") or "local").strip().lower(),  # type: ignore[arg-type]
        auth_mode=(os.getenv("AUTH_MODE") or "none").strip().lower(),  # type: ignore[arg-type]
        storage_backend=(os.getenv("STORAGE_BACKEND") or "local").strip().lower(),  # type: ignore[arg-type]
        storage_local_dir=os.getenv("STORAGE_LOCAL_DIR") or "./data/files",
        jwt_secret=os.getenv("JWT_SECRET") or "change-me-in-production",
        jwt_algorithm=os.getenv("JWT_ALGORITHM") or "HS256",
        jwt_expire_minutes=_parse_int(os.getenv("JWT_EXPIRE_MINUTES"), 1440),
        active_hours_start=active_hours_start,
        active_hours_end=active_hours_end,
        daily_apply_limit=daily_apply_limit,
        default_ui_lang=(os.getenv("DEFAULT_UI_LANG") or "en").strip().lower(),
        preferred_summary_lang=(os.getenv("PREFERRED_SUMMARY_LANG") or "en").strip().lower(),
        scheduler_enabled=scheduler_enabled,
        scan_interval_minutes=scan_interval_minutes,
        dry_run=dry_run,
        application_mode=application_mode,
        headless=_parse_bool(os.getenv("HEADLESS"), False),
        browser_profile_dir=os.getenv("LINKEDIN_BROWSER_PROFILE_DIR") or "browser_profile",
        llm_provider=(os.getenv("LLM_PROVIDER") or "gemini").strip().lower(),
        llm_model=os.getenv("LLM_MODEL") or "gemini-3.5-flash",
        llm_fallback_model=(os.getenv("LLM_FALLBACK_MODEL") or "").strip(),
    )
