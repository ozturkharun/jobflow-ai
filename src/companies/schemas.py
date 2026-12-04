"""Pydantic schemas for AI-driven company qualification and profiling."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class CompanyQualificationResult(BaseModel):
    """Structured outcome of AI company whitelist/blacklist evaluation."""

    decision: Literal["whitelist", "blacklist", "neutral"]
    confidence: int = Field(..., ge=0, le=100)
    reasoning: str = ""
    extracted_profile: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _normalize_llm_output(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "decision" in out and isinstance(out["decision"], str):
            out["decision"] = out["decision"].strip().lower()
        if out.get("reasoning") is None:
            out["reasoning"] = ""
        if out.get("extracted_profile") is None:
            out["extracted_profile"] = {}
        conf = out.get("confidence")
        if conf is None or conf == "":
            out["confidence"] = 50
        else:
            try:
                out["confidence"] = max(0, min(100, int(float(conf))))
            except (TypeError, ValueError):
                out["confidence"] = 50
        return out
