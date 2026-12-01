"""Canonical Pydantic v2 schemas for parsed candidate resumes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ExperienceEntry(BaseModel):
    """Work experience entry extracted from a resume."""

    company: str = ""
    title: str = ""
    location: str = ""
    start_date: str = ""
    end_date: str = ""
    is_current: bool = False
    description: str = ""
    highlights: list[str] = Field(default_factory=list)


class EducationEntry(BaseModel):
    """Education entry extracted from a resume."""

    institution: str = ""
    degree: str = ""
    field_of_study: str = ""
    start_date: str = ""
    end_date: str = ""


class LanguageEntry(BaseModel):
    """Spoken/written language proficiency entry."""

    language: str
    proficiency: str = ""


class CanonicalResume(BaseModel):
    """Universal structured representation of a candidate's CV."""

    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    summary: str = ""
    years_of_experience: float | None = Field(default=None, ge=0)
    skills: list[str] = Field(default_factory=list)
    languages: list[LanguageEntry] = Field(default_factory=list)
    experiences: list[ExperienceEntry] = Field(default_factory=list)
    education: list[EducationEntry] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    links: dict[str, str] = Field(default_factory=dict)
    custom_qa: dict[str, str] = Field(default_factory=dict)
