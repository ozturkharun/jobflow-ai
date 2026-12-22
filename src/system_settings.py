"""Persistent runtime system & scheduler settings store (data/system_settings.json)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DEFAULT_SYSTEM_SETTINGS_PATH = Path("data/system_settings.json")


class SystemRuntimeSettings(BaseModel):
    """User-configurable runtime safety and scheduler settings."""

    dry_run: bool = True
    application_mode: Literal["semi_auto", "full_auto"] = "semi_auto"
    daily_apply_limit: int = Field(default=15, ge=1, le=100)
    active_hours_start: str = "08:00"
    active_hours_end: str = "22:00"
    scheduler_enabled: bool = False
    scan_interval_minutes: int = Field(default=120, ge=15, le=1440)
    security_mode: Literal["unset", "none", "password"] = "unset"


def resolve_system_settings_path(path: Path | None = None) -> Path:
    """Resolve the runtime system settings JSON path."""
    if path is not None:
        return Path(path)
    env_path = (os.getenv("JOBFLOW_SYSTEM_SETTINGS_PATH") or "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_SYSTEM_SETTINGS_PATH


def load_system_runtime_settings(
    path: Path | None = None,
) -> SystemRuntimeSettings | None:
    """Load runtime system settings from JSON if present and valid."""
    target = resolve_system_settings_path(path)
    if not target.exists():
        return None
    try:
        raw = target.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        return SystemRuntimeSettings.model_validate_json(raw)
    except Exception as exc:
        logger.warning("Corrupt system settings at %s (%s); falling back to defaults.", target, exc)
        return None


def save_system_runtime_settings(
    settings: SystemRuntimeSettings,
    path: Path | None = None,
) -> SystemRuntimeSettings:
    """Atomically persist runtime system settings to JSON and return the saved model."""
    target = resolve_system_settings_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    content = settings.model_dump_json(indent=2)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(target.parent), delete=False, suffix=".tmp"
    ) as tmp:
        tmp.write(content)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp_path = Path(tmp.name)
    os.replace(tmp_path, target)
    return settings
