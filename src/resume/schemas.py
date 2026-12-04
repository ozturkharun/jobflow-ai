"""Canonical Pydantic v2 schemas for parsed candidate resumes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator


def _coerce_null_fields(
    data: Any,
    *,
    str_fields: tuple[str, ...] = (),
    bool_fields: tuple[str, ...] = (),
    list_fields: tuple[str, ...] = (),
    str_list_fields: tuple[str, ...] = (),
    str_dict_fields: tuple[str, ...] = (),
) -> Any:
    """Coerce LLM-emitted null values into safe defaults before validation."""
    if not isinstance(data, dict):
        return data

    out = dict(data)
    for key in str_fields:
        if key in out and out[key] is None:
            out[key] = ""
    for key in bool_fields:
        if key in out and out[key] is None:
            out[key] = False
    for key in list_fields:
        if key in out and out[key] is None:
            out[key] = []
    for key in str_list_fields:
        val = out.get(key)
        if val is None and key in out:
            out[key] = []
        elif isinstance(val, list):
            out[key] = [str(item) for item in val if item is not None]
    for key in str_dict_fields:
        val = out.get(key)
        if val is None and key in out:
            out[key] = {}
        elif isinstance(val, dict):
            out[key] = {
                str(k): str(v) for k, v in val.items() if k is not None and v is not None
            }
    return out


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

    @model_validator(mode="before")
    @classmethod
    def _coerce_nulls(cls, data: Any) -> Any:
        return _coerce_null_fields(
            data,
            str_fields=("company", "title", "location", "start_date", "end_date", "description"),
            bool_fields=("is_current",),
            str_list_fields=("highlights",),
        )


class EducationEntry(BaseModel):
    """Education entry extracted from a resume."""

    institution: str = ""
    degree: str = ""
    field_of_study: str = ""
    start_date: str = ""
    end_date: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce_nulls(cls, data: Any) -> Any:
        return _coerce_null_fields(
            data,
            str_fields=("institution", "degree", "field_of_study", "start_date", "end_date"),
        )


class LanguageEntry(BaseModel):
    """Spoken/written language proficiency entry."""

    language: str = ""
    proficiency: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce_nulls(cls, data: Any) -> Any:
        return _coerce_null_fields(data, str_fields=("language", "proficiency"))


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

    @model_validator(mode="before")
    @classmethod
    def _coerce_nulls(cls, data: Any) -> Any:
        out = _coerce_null_fields(
            data,
            str_fields=("full_name", "email", "phone", "location", "summary"),
            list_fields=("languages", "experiences", "education"),
            str_list_fields=("skills", "certifications"),
            str_dict_fields=("links", "custom_qa"),
        )
        if isinstance(out, dict) and "years_of_experience" in out:
            yoe = out["years_of_experience"]
            if yoe is None or (isinstance(yoe, str) and not yoe.strip()):
                out["years_of_experience"] = None
            else:
                try:
                    parsed = float(yoe)
                    out["years_of_experience"] = parsed if parsed >= 0 else None
                except (TypeError, ValueError):
                    out["years_of_experience"] = None
        return out
