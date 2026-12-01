"""Pydantic schemas for AI-driven company qualification and profiling."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class CompanyQualificationResult(BaseModel):
    """Structured outcome of AI company whitelist/blacklist evaluation."""

    decision: Literal["whitelist", "blacklist", "neutral"]
    confidence: int = Field(..., ge=0, le=100)
    reasoning: str = ""
    extracted_profile: dict[str, Any] = Field(default_factory=dict)
