"""Universal resume parsing and candidate profile persistence."""

from src.resume.parser import (
    SUPPORTED_RESUME_EXTENSIONS,
    extract_resume_text,
    parse_resume_to_canonical,
)
from src.resume.schemas import (
    CanonicalResume,
    EducationEntry,
    ExperienceEntry,
    LanguageEntry,
)
from src.resume.service import confirm_candidate_profile, upsert_candidate_profile

__all__ = [
    "CanonicalResume",
    "EducationEntry",
    "ExperienceEntry",
    "LanguageEntry",
    "SUPPORTED_RESUME_EXTENSIONS",
    "confirm_candidate_profile",
    "extract_resume_text",
    "parse_resume_to_canonical",
    "upsert_candidate_profile",
]
