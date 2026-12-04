"""HTTPX-based LLM providers for Gemini, OpenAI/Ollama, and Anthropic."""

from __future__ import annotations

import asyncio
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from src.llm.base import (
    LLMError,
    build_json_instruction,
    validate_json_response,
)

T = TypeVar("T", bound=BaseModel)


class _BaseHTTPProvider:
    """Shared HTTPX client helper for async LLM providers."""

    def __init__(
        self,
        *,
        model: str,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self.timeout = timeout
        self._transport = transport

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.timeout, transport=self._transport)


class GeminiProvider(_BaseHTTPProvider):
    """Google AI Studio Gemini REST (`generateContent`) provider."""

    DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
    TRANSIENT_STATUS_CODES = frozenset({429, 503})
    THINKING_BUDGETS: dict[str, int] = {
        "off": 0,
        "low": 1024,
        "medium": 4096,
        "high": 8192,
    }

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.5-flash",
        fallback_model: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 45.0,
        timeout: float | None = None,
        retry_delay_seconds: float = 1.0,
        thinking_level: str = "default",
        fallback_thinking_level: str = "default",
        web_search: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        resolved_timeout = timeout if timeout is not None else timeout_seconds
        super().__init__(model=model, timeout=resolved_timeout, transport=transport)
        self.api_key = api_key
        self.fallback_model = (fallback_model or "").strip() or None
        self.timeout_seconds = resolved_timeout
        self.retry_delay_seconds = retry_delay_seconds
        self.thinking_level = (thinking_level or "default").strip().lower()
        self.fallback_thinking_level = (
            (fallback_thinking_level or "default").strip().lower()
        )
        self.web_search = bool(web_search)
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

    async def _post_generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> str:
        if not self.api_key:
            raise LLMError("LLM_API_KEY is required for GeminiProvider.")

        generation_config: dict[str, Any] = {"temperature": temperature}
        if json_mode and not self.web_search:
            generation_config["responseMimeType"] = "application/json"
        if self.thinking_level in self.THINKING_BUDGETS:
            generation_config["thinkingConfig"] = {
                "thinkingBudget": self.THINKING_BUDGETS[self.thinking_level]
            }

        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if self.web_search:
            payload["tools"] = [{"google_search": {}}]

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }

        try:
            async with self._build_client() as client:
                url = f"{self.base_url}/models/{self.model}:generateContent"
                response = await client.post(url, json=payload, headers=headers)

                if response.status_code in self.TRANSIENT_STATUS_CODES:
                    await asyncio.sleep(self.retry_delay_seconds)
                    response = await client.post(url, json=payload, headers=headers)

                if (
                    response.status_code == 400
                    and "thinkingConfig" in generation_config
                    and "thinking" in response.text.lower()
                ):
                    no_think_cfg = dict(generation_config)
                    no_think_cfg.pop("thinkingConfig", None)
                    no_think_payload = dict(payload)
                    no_think_payload["generationConfig"] = no_think_cfg
                    response = await client.post(
                        url, json=no_think_payload, headers=headers
                    )

                if (
                    response.status_code in self.TRANSIENT_STATUS_CODES
                    and self.fallback_model
                    and self.fallback_model != self.model
                ):
                    fallback_gen_cfg = dict(generation_config)
                    if self.fallback_thinking_level in self.THINKING_BUDGETS:
                        fallback_gen_cfg["thinkingConfig"] = {
                            "thinkingBudget": self.THINKING_BUDGETS[
                                self.fallback_thinking_level
                            ]
                        }
                    else:
                        fallback_gen_cfg.pop("thinkingConfig", None)
                    fallback_payload = dict(payload)
                    fallback_payload["generationConfig"] = fallback_gen_cfg
                    fallback_url = (
                        f"{self.base_url}/models/{self.fallback_model}:generateContent"
                    )
                    response = await client.post(
                        fallback_url, json=fallback_payload, headers=headers
                    )
        except httpx.HTTPError as exc:
            raise LLMError(f"Gemini request failed: {exc}") from exc

        if response.status_code >= 400:
            raise LLMError(
                f"Gemini API error ({response.status_code}): {response.text[:500]}"
            )

        data = response.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
            non_thought = "".join(
                part.get("text", "") for part in parts if not part.get("thought")
            )
            text = (
                non_thought
                if non_thought.strip()
                else "".join(part.get("text", "") for part in parts)
            )
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected Gemini response structure: {data}") from exc

        if not text.strip():
            raise LLMError("Gemini returned an empty response.")
        return text

    async def generate_text(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
    ) -> str:
        """Generate plain text via Gemini generateContent."""
        return await self._post_generate(
            prompt, system=system, temperature=temperature, json_mode=False
        )

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        """Generate structured JSON validated against `schema`."""
        full_prompt = f"{prompt}\n\n{build_json_instruction(schema)}"
        raw = await self._post_generate(
            full_prompt, system=system, temperature=temperature, json_mode=True
        )
        return validate_json_response(raw, schema)


class OpenAICompatibleProvider(_BaseHTTPProvider):
    """OpenAI and Ollama-compatible `/v1/chat/completions` provider."""

    DEFAULT_BASE_URL = "https://api.openai.com/v1"

    def __init__(
        self,
        *,
        api_key: str = "",
        model: str = "gpt-4o-mini",
        base_url: str | None = None,
        timeout: float = 60.0,
        thinking_level: str = "default",
        web_search: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(model=model, timeout=timeout, transport=transport)
        self.api_key = api_key
        self.thinking_level = (thinking_level or "default").strip().lower()
        self.web_search = bool(web_search)
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

    async def _post_chat(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
        json_mode: bool = False,
    ) -> str:
        url = f"{self.base_url}/chat/completions"
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            async with self._build_client() as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise LLMError(f"OpenAI-compatible request failed: {exc}") from exc

        if response.status_code >= 400:
            raise LLMError(
                f"OpenAI-compatible API error ({response.status_code}): {response.text[:500]}"
            )

        data = response.json()
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(
                f"Unexpected OpenAI-compatible response structure: {data}"
            ) from exc

        if not isinstance(text, str) or not text.strip():
            raise LLMError("OpenAI-compatible provider returned an empty response.")
        return text

    async def generate_text(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
    ) -> str:
        """Generate plain text via `/chat/completions`."""
        return await self._post_chat(
            prompt, system=system, temperature=temperature, json_mode=False
        )

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        """Generate structured JSON validated against `schema`."""
        full_prompt = f"{prompt}\n\n{build_json_instruction(schema)}"
        raw = await self._post_chat(
            full_prompt, system=system, temperature=temperature, json_mode=True
        )
        return validate_json_response(raw, schema)


class AnthropicProvider(_BaseHTTPProvider):
    """Anthropic Messages API (`/v1/messages`) provider."""

    DEFAULT_BASE_URL = "https://api.anthropic.com/v1"
    API_VERSION = "2023-06-01"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "claude-3-5-sonnet-latest",
        base_url: str | None = None,
        max_tokens: int = 4096,
        timeout: float = 60.0,
        thinking_level: str = "default",
        web_search: bool = False,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(model=model, timeout=timeout, transport=transport)
        self.api_key = api_key
        self.thinking_level = (thinking_level or "default").strip().lower()
        self.web_search = bool(web_search)
        self.base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")
        self.max_tokens = max_tokens

    async def _post_message(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
    ) -> str:
        if not self.api_key:
            raise LLMError("LLM_API_KEY is required for AnthropicProvider.")

        url = f"{self.base_url}/messages"
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            payload["system"] = system

        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": self.API_VERSION,
        }

        try:
            async with self._build_client() as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise LLMError(f"Anthropic request failed: {exc}") from exc

        if response.status_code >= 400:
            raise LLMError(
                f"Anthropic API error ({response.status_code}): {response.text[:500]}"
            )

        data = response.json()
        try:
            blocks = data["content"]
            text = "".join(
                block.get("text", "")
                for block in blocks
                if block.get("type") == "text"
            )
        except (KeyError, TypeError) as exc:
            raise LLMError(f"Unexpected Anthropic response structure: {data}") from exc

        if not text.strip():
            raise LLMError("Anthropic returned an empty response.")
        return text

    async def generate_text(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
    ) -> str:
        """Generate plain text via Anthropic `/messages`."""
        return await self._post_message(prompt, system=system, temperature=temperature)

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        """Generate structured JSON validated against `schema`."""
        full_prompt = f"{prompt}\n\n{build_json_instruction(schema)}"
        raw = await self._post_message(
            full_prompt, system=system, temperature=temperature
        )
        return validate_json_response(raw, schema)
