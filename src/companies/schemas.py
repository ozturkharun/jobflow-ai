"""Pydantic schemas for AI-driven company qualification and profiling."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


def _clamp_optional_score(val: Any, default: int | None = None) -> int | None:
    if val is None or val == "":
        return default
    try:
        return max(0, min(100, int(float(val))))
    except (TypeError, ValueError):
        return default


class CompanyScoreBreakdown(BaseModel):
    """Sub-scores explaining a company's overall AI fit score."""

    whitelist_fit: int | None = Field(default=None, ge=0, le=100)
    blacklist_safety: int | None = Field(default=None, ge=0, le=100)
    profile_clarity: int = Field(default=50, ge=0, le=100)

    @model_validator(mode="before")
    @classmethod
    def _normalize_breakdown(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return {}
        out = dict(data)
        out["whitelist_fit"] = _clamp_optional_score(out.get("whitelist_fit"), None)
        out["blacklist_safety"] = _clamp_optional_score(
            out.get("blacklist_safety"), None
        )
        clarity = _clamp_optional_score(out.get("profile_clarity"), 50)
        out["profile_clarity"] = 50 if clarity is None else clarity
        return out


class CompanyQualificationResult(BaseModel):
    """Structured outcome of AI company whitelist/blacklist evaluation."""

    decision: Literal["whitelist", "blacklist", "neutral"]
    confidence: int = Field(..., ge=0, le=100)
    company_score: int | None = Field(default=None, ge=0, le=100)
    score_breakdown: CompanyScoreBreakdown = Field(
        default_factory=CompanyScoreBreakdown
    )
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
        if out.get("score_breakdown") is None:
            out["score_breakdown"] = {}
        out["company_score"] = _clamp_optional_score(out.get("company_score"), None)
        conf = _clamp_optional_score(out.get("confidence"), 50)
        out["confidence"] = 50 if conf is None else conf
        return out
