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
from src.llm.settings_store import load_llm_runtime_settings

DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-3.5-flash",
    "openai": "gpt-4o-mini",
    "openai_compatible": "gpt-4o-mini",
    "other": "gpt-4o-mini",
    "custom": "gpt-4o-mini",
    "ollama": "llama3.1",
    "anthropic": "claude-3-5-sonnet-latest",
}


def get_llm_provider(
    task: str | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> LLMProvider:
    """Instantiate an LLMProvider from arguments or environment variables.

    Supports per-task model overrides via `LLM_<TASK>_MODEL` (e.g.
    `LLM_MATCH_MODEL`, `LLM_FORM_MODEL`).
    """
    load_dotenv()
    runtime = load_llm_runtime_settings()

    provider_name = (
        provider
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
        or (runtime.model.strip() if runtime and runtime.model.strip() else None)
        or (os.getenv("LLM_MODEL") or "").strip()
        or DEFAULT_MODELS[provider_name]
    )
    resolved_api_key = (
        api_key
        if api_key is not None
        else (
            runtime.api_key.strip()
            if runtime and runtime.api_key.strip()
            else os.getenv("LLM_API_KEY", "")
        )
    )
    resolved_base_url = (
        base_url
        if base_url is not None
        else (
            (runtime.base_url.strip() if runtime and runtime.base_url.strip() else None)
            or (os.getenv("LLM_BASE_URL") or "").strip()
            or None
        )
    )

    resolved_fallback_model = (
        (
            runtime.fallback_model.strip()
            if runtime and runtime.fallback_model.strip()
            else None
        )
        or (os.getenv("LLM_FALLBACK_MODEL") or "").strip()
        or None
    )

    if provider_name == "gemini":
        return GeminiProvider(
            api_key=resolved_api_key,
            model=resolved_model,
            fallback_model=resolved_fallback_model,
            base_url=resolved_base_url,
            transport=transport,
        )

    if provider_name in {"openai", "openai_compatible", "ollama", "other", "custom"}:
        if provider_name == "ollama" and not resolved_base_url:
            resolved_base_url = "http://localhost:11434/v1"
        return OpenAICompatibleProvider(
            api_key=resolved_api_key,
            model=resolved_model,
            base_url=resolved_base_url,
            transport=transport,
        )

    return AnthropicProvider(
        api_key=resolved_api_key,
        model=resolved_model,
        base_url=resolved_base_url,
        transport=transport,
    )
