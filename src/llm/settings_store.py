"""Persistent runtime LLM & multi-API settings store (data/llm_settings.json)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_LLM_SETTINGS_PATH = Path("data/llm_settings.json")
MAX_API_CONNECTIONS = 10

AI_FEATURE_PIPELINE_ORDER: list[str] = [
    "cv_parser",
    "company_qualifier",
    "job_matcher",
    "translator",
    "cv_tailor",
    "form_filler",
]

DEFAULT_FEATURE_WEB_SEARCH: dict[str, bool] = {
    "cv_parser": False,
    "company_qualifier": True,
    "job_matcher": False,
    "cv_tailor": False,
    "form_filler": False,
    "translator": False,
}

THINKING_LEVELS: tuple[str, ...] = ("default", "off", "low", "medium", "high")

PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    "gemini": "Gemini",
    "openai": "OpenAI",
    "ollama": "Ollama",
    "anthropic": "Anthropic",
    "other": "Other",
    "custom": "Other",
}


class APIConnectionConfig(BaseModel):
    """Single API connection entry in the user's API pool (1..10)."""

    id: str = "api-1"
    index: int = Field(default=1, ge=1, le=MAX_API_CONNECTIONS)
    provider: str = "gemini"
    label: str = ""
    api_key: str = ""
    base_url: str = ""

    def format_display_name(self) -> str:
        """Return `#<index> · <Provider> (<label>)` display string."""
        prov_name = PROVIDER_DISPLAY_NAMES.get(
            self.provider.strip().lower(), self.provider.strip().title() or "API"
        )
        lbl = self.label.strip()
        if lbl:
            return f"#{self.index} · {prov_name} ({lbl})"
        return f"#{self.index} · {prov_name}"


class AIFeatureConfig(BaseModel):
    """Per-AI-feature model, thinking level, web search, and feature settings."""

    api_id: str = ""
    model: str = ""
    fallback_model: str = ""
    thinking_level: str = "default"
    fallback_thinking_level: str = "default"
    web_search: bool = False
    settings: dict[str, Any] = Field(default_factory=dict)


class LLMRuntimeSettings(BaseModel):
    """User-configurable multi-API and per-feature AI settings persisted outside .env."""

    provider: str = "gemini"
    model: str = ""
    fallback_model: str = ""
    base_url: str = ""
    api_key: str = ""
    apis: list[APIConnectionConfig] = Field(default_factory=list)
    features: dict[str, AIFeatureConfig] = Field(default_factory=dict)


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


def _migrate_legacy_to_apis(settings: LLMRuntimeSettings) -> LLMRuntimeSettings:
    """Ensure legacy top-level provider/key is represented as API #1 when `apis` is empty."""
    if not settings.apis and (
        settings.provider.strip()
        or settings.api_key.strip()
        or settings.base_url.strip()
    ):
        settings.apis = [
            APIConnectionConfig(
                id="api-1",
                index=1,
                provider=(settings.provider or "gemini").strip().lower(),
                label="",
                api_key=settings.api_key.strip(),
                base_url=settings.base_url.strip(),
            )
        ]
    # Ensure newly added features (e.g. translator) exist with sane defaults
    if settings.apis:
        default_api_id = settings.apis[0].id
        for feat_key in AI_FEATURE_PIPELINE_ORDER:
            if feat_key not in settings.features:
                settings.features[feat_key] = AIFeatureConfig(
                    api_id=default_api_id,
                    web_search=DEFAULT_FEATURE_WEB_SEARCH.get(feat_key, False),
                )
    return settings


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
    parsed = LLMRuntimeSettings.model_validate_json(raw)
    return _migrate_legacy_to_apis(parsed)


def save_llm_runtime_settings(
    settings: LLMRuntimeSettings,
    path: Path | None = None,
    *,
    preserve_existing_key: bool = True,
) -> LLMRuntimeSettings:
    """Persist runtime LLM settings to JSON, optionally keeping existing api_key."""
    target = resolve_llm_settings_path(path)
    existing = load_llm_runtime_settings(target)
    resolved_key = settings.api_key.strip()
    if preserve_existing_key and not resolved_key and existing and existing.api_key.strip():
        same_provider = (
            (settings.provider.strip().lower() or "gemini")
            == (existing.provider.strip().lower() or "gemini")
        )
        same_base_url = settings.base_url.strip().rstrip("/") == existing.base_url.strip().rstrip("/")
        if same_provider and same_base_url:
            resolved_key = existing.api_key.strip()

    apis = list(settings.apis)
    if not apis:
        apis = [
            APIConnectionConfig(
                id="api-1",
                index=1,
                provider=settings.provider.strip().lower() or "gemini",
                label="",
                api_key=resolved_key,
                base_url=settings.base_url.strip(),
            )
        ]
    elif preserve_existing_key and resolved_key and not apis[0].api_key.strip():
        apis[0].api_key = resolved_key

    features = dict(settings.features)
    if not features and existing and existing.features:
        features = dict(existing.features)

    to_save = LLMRuntimeSettings(
        provider=settings.provider.strip().lower(),
        model=settings.model.strip(),
        fallback_model=settings.fallback_model.strip(),
        base_url=settings.base_url.strip(),
        api_key=resolved_key,
        apis=apis,
        features=features,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(to_save.model_dump_json(indent=2), encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return to_save


def save_ai_runtime_settings(
    apis: list[APIConnectionConfig],
    features: dict[str, AIFeatureConfig],
    path: Path | None = None,
    *,
    preserve_existing_key: bool = True,
) -> LLMRuntimeSettings:
    """Persist multi-API pool (1..10) and per-feature AI configs cleanly."""
    if not apis:
        raise ValueError("At least 1 API connection is required.")
    if len(apis) > MAX_API_CONNECTIONS:
        raise ValueError(
            f"Maximum {MAX_API_CONNECTIONS} API connections are allowed (got {len(apis)})."
        )

    target = resolve_llm_settings_path(path)
    existing = load_llm_runtime_settings(target)
    existing_by_id: dict[str, APIConnectionConfig] = {}
    if existing:
        for item in existing.apis:
            if item.api_key.strip():
                existing_by_id[item.id] = item
        if existing.api_key.strip() and "api-1" not in existing_by_id:
            existing_by_id["api-1"] = APIConnectionConfig(
                id="api-1",
                index=1,
                provider=existing.provider,
                label="",
                api_key=existing.api_key.strip(),
                base_url=existing.base_url,
            )

    normalized_apis: list[APIConnectionConfig] = []
    for idx, conn in enumerate(apis, start=1):
        conn_id = conn.id.strip() or f"api-{idx}"
        conn_provider = conn.provider.strip().lower() or "gemini"
        conn_base = conn.base_url.strip()
        key = conn.api_key.strip()
        if preserve_existing_key and not key:
            prev = existing_by_id.get(conn_id)
            if prev is not None:
                prev_prov = prev.provider.strip().lower() or "gemini"
                prev_base = prev.base_url.strip().rstrip("/")
                if conn_provider == prev_prov and conn_base.rstrip("/") == prev_base:
                    key = prev.api_key.strip()
        normalized_apis.append(
            APIConnectionConfig(
                id=conn_id,
                index=idx,
                provider=conn_provider,
                label=conn.label.strip(),
                api_key=key,
                base_url=conn_base,
            )
        )

    normalized_features: dict[str, AIFeatureConfig] = {}
    for feat_key, feat in features.items():
        thinking = (feat.thinking_level or "default").strip().lower()
        if thinking not in THINKING_LEVELS:
            raise ValueError(
                f"Unsupported thinking_level {thinking!r} for {feat_key!r}. "
                f"Expected one of {THINKING_LEVELS}."
            )
        fallback_thinking = (feat.fallback_thinking_level or "default").strip().lower()
        if fallback_thinking not in THINKING_LEVELS:
            raise ValueError(
                f"Unsupported fallback_thinking_level {fallback_thinking!r} for {feat_key!r}. "
                f"Expected one of {THINKING_LEVELS}."
            )
        normalized_features[feat_key] = AIFeatureConfig(
            api_id=feat.api_id.strip(),
            model=feat.model.strip(),
            fallback_model=feat.fallback_model.strip(),
            thinking_level=thinking,
            fallback_thinking_level=fallback_thinking,
            web_search=bool(feat.web_search),
            settings=dict(feat.settings or {}),
        )

    primary_api = normalized_apis[0]
    primary_feat = normalized_features.get("job_matcher") or next(
        iter(normalized_features.values()), None
    )
    legacy_model = (
        primary_feat.model
        if primary_feat and primary_feat.model
        else (existing.model if existing else "")
    )
    legacy_fallback = (
        primary_feat.fallback_model
        if primary_feat and primary_feat.fallback_model
        else (existing.fallback_model if existing else "")
    )

    to_save = LLMRuntimeSettings(
        provider=primary_api.provider,
        model=legacy_model,
        fallback_model=legacy_fallback,
        base_url=primary_api.base_url,
        api_key=primary_api.api_key,
        apis=normalized_apis,
        features=normalized_features,
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(to_save.model_dump_json(indent=2), encoding="utf-8")
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return to_save
