"""Persistent runtime LLM settings store (data/llm_settings.json)."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel

DEFAULT_LLM_SETTINGS_PATH = Path("data/llm_settings.json")


class LLMRuntimeSettings(BaseModel):
    """User-configurable LLM settings persisted outside .env."""

    provider: str = "gemini"
    model: str = ""
    fallback_model: str = ""
    base_url: str = ""
    api_key: str = ""


def resolve_llm_settings_path(path: Path | None = None) -> Path:
    """Resolve the runtime LLM settings JSON path."""
    if path is not None:
        return Path(path)
    env_path = (os.getenv("JOBFLOW_LLM_SETTINGS_PATH") or "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_LLM_SETTINGS_PATH


def mask_api_key(key: str) -> str:
    """Return a masked representation of an API key (e.g. 'AIza...89ab')."""
    cleaned = (key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}...{cleaned[-4:]}"


def load_llm_runtime_settings(
    path: Path | None = None,
) -> LLMRuntimeSettings | None:
    """Load runtime LLM settings from JSON if present and valid."""
    target = resolve_llm_settings_path(path)
    if not target.exists():
        return None
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return None
    return LLMRuntimeSettings.model_validate_json(raw)


def save_llm_runtime_settings(
    settings: LLMRuntimeSettings,
    path: Path | None = None,
    *,
    preserve_existing_key: bool = True,
) -> LLMRuntimeSettings:
    """Persist runtime LLM settings to JSON, optionally keeping existing api_key."""
    target = resolve_llm_settings_path(path)
    resolved_key = settings.api_key.strip()
    if preserve_existing_key and not resolved_key:
        existing = load_llm_runtime_settings(target)
        if existing and existing.api_key.strip():
            resolved_key = existing.api_key.strip()

    to_save = LLMRuntimeSettings(
        provider=settings.provider.strip().lower(),
        model=settings.model.strip(),
        fallback_model=settings.fallback_model.strip(),
        base_url=settings.base_url.strip(),
        api_key=resolved_key,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(to_save.model_dump_json(indent=2), encoding="utf-8")
    return to_save
