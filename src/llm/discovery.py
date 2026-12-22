"""Live model discovery across Gemini, OpenAI/Other, Ollama, and Anthropic."""

from __future__ import annotations

import re

import httpx

from src.llm.base import LLMError

_GEMINI_EXCLUDED_TOKENS = (
    "-tts",
    "-image",
    "-transcribe",
    "-audio",
    "imagen",
    "veo",
    "embedding",
    "aqa",
    "robotics",
    "computer-use",
    "live",
)
_GEMINI_LATEST_ALIASES = frozenset(
    {
        "gemini-flash-latest",
        "gemini-flash-lite-latest",
        "gemini-pro-latest",
    }
)
_GEMINI_VERSION_RE = re.compile(r"^gemini-(\d+)(?:\.(\d+))?(?:-|$)")


def _is_allowed_gemini_model(model_id: str) -> bool:
    """Keep only Gemini >= 3.5 text-generation models and -latest aliases."""
    lower = model_id.strip().lower()
    if not lower:
        return False
    if any(tok in lower for tok in _GEMINI_EXCLUDED_TOKENS):
        return False
    if lower in _GEMINI_LATEST_ALIASES:
        return True
    match = _GEMINI_VERSION_RE.match(lower)
    if not match:
        return False
    major = int(match.group(1))
    minor = int(match.group(2) or 0)
    return (major, minor) >= (3, 5)


async def list_available_models(
    provider: str,
    *,
    api_key: str = "",
    base_url: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 15.0,
) -> tuple[list[str], str]:
    """Query the provider's live models endpoint and return `(sorted_models, 'live')`."""
    prov = (provider or "").strip().lower()
    key = (api_key or "").strip()
    url_base = (base_url or "").strip().rstrip("/")

    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            if prov == "gemini":
                if not key:
                    raise LLMError("Gemini model listesi için API anahtarı gerekli.")
                root = url_base or "https://generativelanguage.googleapis.com/v1beta"
                resp = await client.get(f"{root}/models", headers={"x-goog-api-key": key})
                if resp.status_code >= 400:
                    raise LLMError(
                        f"Gemini model listesi alınamadı ({resp.status_code}): {resp.text[:300]}"
                    )
                data = resp.json()
                models = [
                    model_id
                    for item in data.get("models", [])
                    if "generateContent" in (item.get("supportedGenerationMethods") or [])
                    and item.get("name")
                    for model_id in [str(item.get("name", "")).removeprefix("models/")]
                    if _is_allowed_gemini_model(model_id)
                ]
                return sorted(set(models)), "live"

            if prov in {"openai", "openai_compatible", "other", "custom"}:
                if prov in {"other", "custom"} and not url_base:
                    raise LLMError("Özel (Other) sağlayıcı için Base URL gerekli.")
                if prov == "openai" and not key:
                    raise LLMError("OpenAI model listesi için API anahtarı gerekli.")
                root = url_base or "https://api.openai.com/v1"
                headers = {"Authorization": f"Bearer {key}"} if key else {}
                resp = await client.get(f"{root}/models", headers=headers)
                if resp.status_code >= 400:
                    raise LLMError(
                        f"Model listesi alınamadı ({resp.status_code}): {resp.text[:300]}"
                    )
                data = resp.json()
                models = [
                    str(item["id"])
                    for item in data.get("data", [])
                    if isinstance(item, dict) and item.get("id")
                ]
                return sorted(set(models)), "live"

            if prov == "ollama":
                ollama_root = (
                    url_base[:-3] if url_base.endswith("/v1") else url_base
                ) or "http://localhost:11434"
                resp = await client.get(f"{ollama_root}/api/tags")
                if resp.status_code < 400:
                    data = resp.json()
                    models = [
                        str(item["name"])
                        for item in data.get("models", [])
                        if isinstance(item, dict) and item.get("name")
                    ]
                    if models:
                        return sorted(set(models)), "live"

                v1_root = url_base if url_base.endswith("/v1") else f"{ollama_root}/v1"
                fallback_resp = await client.get(f"{v1_root}/models")
                if fallback_resp.status_code >= 400:
                    raise LLMError(
                        f"Ollama model listesi alınamadı ({fallback_resp.status_code}): {fallback_resp.text[:300]}"
                    )
                data = fallback_resp.json()
                models = [
                    str(item["id"])
                    for item in data.get("data", [])
                    if isinstance(item, dict) and item.get("id")
                ]
                return sorted(set(models)), "live"

            if prov == "anthropic":
                if not key:
                    raise LLMError("Anthropic model listesi için API anahtarı gerekli.")
                root = url_base or "https://api.anthropic.com/v1"
                headers = {
                    "x-api-key": key,
                    "anthropic-version": "2023-06-01",
                }
                resp = await client.get(f"{root}/models", headers=headers)
                if resp.status_code >= 400:
                    raise LLMError(
                        f"Anthropic model listesi alınamadı ({resp.status_code}): {resp.text[:300]}"
                    )
                data = resp.json()
                models = [
                    str(item["id"])
                    for item in data.get("data", [])
                    if isinstance(item, dict) and item.get("id")
                ]
                return sorted(set(models)), "live"

            raise LLMError(f"Desteklenmeyen LLM sağlayıcısı: {provider!r}")
    except httpx.HTTPError as exc:
        raise LLMError(f"Model listesi isteği başarısız: {exc}") from exc
