"""Base protocol and JSON helpers for multi-provider LLM adapters."""

from __future__ import annotations

import json
import re
from typing import Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """Raised when an LLM provider request or response parsing fails."""


def extract_json_payload(raw_text: str) -> str:
    """Extract a JSON object or array string from raw LLM output."""
    text = raw_text.strip()
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    if text.startswith("{") or text.startswith("["):
        return text

    obj_start = text.find("{")
    obj_end = text.rfind("}")
    if obj_start != -1 and obj_end > obj_start:
        return text[obj_start : obj_end + 1]

    arr_start = text.find("[")
    arr_end = text.rfind("]")
    if arr_start != -1 and arr_end > arr_start:
        return text[arr_start : arr_end + 1]

    return text


def validate_json_response(raw_text: str, schema: type[T]) -> T:
    """Parse raw LLM text into the target Pydantic model."""
    payload = extract_json_payload(raw_text)
    try:
        return schema.model_validate_json(payload)
    except ValidationError as exc:
        raise LLMError(f"Failed to validate LLM JSON against {schema.__name__}: {exc}") from exc


def build_json_instruction(schema: type[BaseModel]) -> str:
    """Return a concise JSON-schema instruction suffix for structured outputs."""
    schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
    return (
        "Respond ONLY with a valid JSON object (no markdown fences or extra commentary) "
        f"matching this JSON Schema:\n{schema_json}"
    )


@runtime_checkable
class LLMProvider(Protocol):
    """Protocol implemented by all LLM backend providers."""

    model: str

    async def generate_text(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.2,
    ) -> str:
        """Generate a plain-text completion."""
        ...

    async def generate_json(
        self,
        prompt: str,
        schema: type[T],
        *,
        system: str | None = None,
        temperature: float = 0.1,
    ) -> T:
        """Generate a structured JSON response validated against `schema`."""
        ...
