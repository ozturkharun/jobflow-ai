"""Core contracts and domain models for job source engines."""

from src.core.engine import JobSourceEngine
from src.core.models import (
    ApplyFlowSpec,
    ApplyResult,
    EngineStatus,
    FormAnswers,
    FormField,
    RawJobPosting,
    SearchCriteria,
)

__all__ = [
    "ApplyFlowSpec",
    "ApplyResult",
    "EngineStatus",
    "FormAnswers",
    "FormField",
    "JobSourceEngine",
    "RawJobPosting",
    "SearchCriteria",
]
