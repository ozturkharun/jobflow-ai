"""Factory for resolving configured LLMProvider instances."""

from __future__ import annotations

import os

import httpx
from dotenv import load_dotenv

from src.llm.base import LLMProvider
from src.llm.providers import (
    AnthropicProvider,
    GeminiProvider,
    OpenAICompatibleProvider,
)
from src.llm.settings_store import (
    DEFAULT_FEATURE_WEB_SEARCH,
    APIConnectionConfig,
    load_llm_runtime_settings,
)

DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-3.5-flash",
    "openai": "gpt-4o-mini",
    "openai_compatible": "gpt-4o-mini",
    "other": "gpt-4o-mini",
    "custom": "gpt-4o-mini",
    "ollama": "llama3.1",
    "anthropic": "claude-3-5-sonnet-latest",
}

TASK_ALIASES: dict[str, str] = {
    "cv_parse": "cv_parser",
    "cv_parser": "cv_parser",
    "company_qualifier": "company_qualifier",
    "match": "job_matcher",
    "job_matcher": "job_matcher",
    "cv_tailor": "cv_tailor",
    "form": "form_filler",
    "form_filler": "form_filler",
    "translate": "translator",
    "translator": "translator",
}


def get_llm_provider(
    task: str | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    thinking_level: str | None = None,
    fallback_thinking_level: str | None = None,
    web_search: bool | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LLMProvider:
    """Instantiate an LLMProvider from arguments, per-feature AI config, or env.

    Supports task aliases (`cv_parse`, `company_qualifier`, `match`, `cv_tailor`,
    `form`) and per-task model env overrides (`LLM_<TASK>_MODEL`).
    """
    load_dotenv()
    runtime = load_llm_runtime_settings()

    feature_key = TASK_ALIASES.get((task or "").strip().lower()) if task else None
    feature_cfg = (
        runtime.features.get(feature_key) if runtime and feature_key else None
    )

    api_conn: APIConnectionConfig | None = None
    if runtime and runtime.apis:
        if feature_cfg and feature_cfg.api_id:
            api_conn = next(
                (a for a in runtime.apis if a.id == feature_cfg.api_id), None
            )
        if api_conn is None:
            api_conn = runtime.apis[0]

    provider_name = (
        provider
        or (api_conn.provider.strip() if api_conn and api_conn.provider.strip() else None)
        or (runtime.provider.strip() if runtime and runtime.provider.strip() else None)
        or os.getenv("LLM_PROVIDER")
        or "gemini"
    ).strip().lower()
    if provider_name not in DEFAULT_MODELS:
        raise ValueError(
            f"Unsupported LLM_PROVIDER: {provider_name!r}. "
            f"Expected one of {sorted(DEFAULT_MODELS)}."
        )

    task_model = os.getenv(f"LLM_{task.strip().upper()}_MODEL") if task else None
    resolved_model = (
        model
        or (task_model.strip() if task_model else None)
        or (feature_cfg.model.strip() if feature_cfg and feature_cfg.model.strip() else None)
        or (runtime.model.strip() if runtime and runtime.model.strip() else None)
        or (os.getenv("LLM_MODEL") or "").strip()
        or DEFAULT_MODELS[provider_name]
    )
    resolved_api_key = (
        api_key
        if api_key is not None
        else (
            api_conn.api_key.strip()
            if api_conn and api_conn.api_key.strip()
            else (
                runtime.api_key.strip()
                if runtime and runtime.api_key.strip()
                else os.getenv("LLM_API_KEY", "")
            )
        )
    )
    resolved_base_url = (
        base_url
        if base_url is not None
        else (
            (api_conn.base_url.strip() if api_conn and api_conn.base_url.strip() else None)
            or (runtime.base_url.strip() if runtime and runtime.base_url.strip() else None)
            or (os.getenv("LLM_BASE_URL") or "").strip()
            or None
        )
    )
    resolved_fallback_model = (
        (
            feature_cfg.fallback_model.strip()
            if feature_cfg and feature_cfg.fallback_model.strip()
            else None
        )
        or (
            runtime.fallback_model.strip()
            if runtime and runtime.fallback_model.strip()
            else None
        )
        or (os.getenv("LLM_FALLBACK_MODEL") or "").strip()
        or None
    )
    resolved_thinking = (
        thinking_level
        or (feature_cfg.thinking_level if feature_cfg else None)
        or "default"
    )
    resolved_fallback_thinking = (
        fallback_thinking_level
        or (feature_cfg.fallback_thinking_level if feature_cfg else None)
        or "default"
    )
    resolved_web_search = (
        web_search
        if web_search is not None
        else (
            feature_cfg.web_search
            if feature_cfg is not None
            else DEFAULT_FEATURE_WEB_SEARCH.get(feature_key or "", False)
        )
    )

    if provider_name == "gemini":
        return GeminiProvider(
            api_key=resolved_api_key,
            model=resolved_model,
            fallback_model=resolved_fallback_model,
            base_url=resolved_base_url,
            thinking_level=resolved_thinking,
            fallback_thinking_level=resolved_fallback_thinking,
            web_search=resolved_web_search,
            transport=transport,
        )

    if provider_name in {"openai", "openai_compatible", "ollama", "other", "custom"}:
        if provider_name == "ollama" and not resolved_base_url:
            resolved_base_url = "http://localhost:11434/v1"
        return OpenAICompatibleProvider(
            api_key=resolved_api_key,
            model=resolved_model,
            base_url=resolved_base_url,
            thinking_level=resolved_thinking,
            web_search=resolved_web_search,
            transport=transport,
        )

    return AnthropicProvider(
        api_key=resolved_api_key,
        model=resolved_model,
        base_url=resolved_base_url,
        thinking_level=resolved_thinking,
        web_search=resolved_web_search,
        transport=transport,
    )
