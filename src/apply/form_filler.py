"""Map ApplyFlowSpec form fields from CanonicalResume, preferences, and LLM."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from src.apply.qa_memory import lookup_qa_memory
from src.core.models import ApplyFlowSpec, FormAnswers, FormField
from src.llm.base import LLMProvider
from src.resume.schemas import CanonicalResume

_FORM_FILL_SYSTEM_PROMPT = (
    "You are filling out a job application form on behalf of a candidate. "
    "Use ONLY factual information from the candidate's resume and preferences. "
    "If a required question asks for subjective/private info not present in the resume "
    "or preferences (e.g. exact salary expectation when not provided, visa sponsorship status "
    "when unknown, or legal declarations), put its field_id in `uncertain_field_ids` instead of guessing."
)


class FilledFormPlan(BaseModel):
    """Prepared form answers and human-in-the-loop flags."""

    answers: FormAnswers
    needs_human_input: bool = False
    unanswered_fields: list[str] = Field(default_factory=list)
    field_sources: dict[str, str] = Field(default_factory=dict)


class _LLMFieldAnswers(BaseModel):
    """Structured LLM output for open/custom application questions."""

    answers: dict[str, str] = Field(default_factory=dict)
    uncertain_field_ids: list[str] = Field(default_factory=list)


def _match_option(value: str, options: list[str]) -> str:
    """Match a candidate value to the closest select option if options are provided."""
    if not options:
        return value
    val_lower = value.strip().lower()
    for opt in options:
        if opt.strip().lower() == val_lower:
            return opt
    for opt in options:
        if val_lower and val_lower in opt.strip().lower():
            return opt
    return value


def _deterministic_lookup(
    field: FormField,
    resume: CanonicalResume,
    preferences: dict[str, Any],
) -> str | None:
    """Try to answer a field deterministically from CanonicalResume or preferences."""
    label_lower = field.label.lower()

    # Check custom_qa and preferences by exact/substring label match first
    for source_map in (resume.custom_qa, preferences):
        for k, v in source_map.items():
            if k.strip().lower() == label_lower or k.strip().lower() in label_lower:
                if v is not None and str(v).strip() != "":
                    return _match_option(str(v), field.options)

    if any(k in label_lower for k in ("e-posta", "email", "e-mail")):
        if resume.email:
            return _match_option(resume.email, field.options)
    if any(k in label_lower for k in ("telefon", "phone", "mobile", "cep")):
        if resume.phone:
            return _match_option(resume.phone, field.options)
    if any(k in label_lower for k in ("ad soyad", "full name", "isim")):
        if resume.full_name:
            return resume.full_name
    if any(k in label_lower for k in ("şehir", "city", "konum", "location")):
        if resume.location:
            return _match_option(resume.location, field.options)
    if any(
        k in label_lower
        for k in ("toplam deneyim", "years of experience", "kaç yıl", "work experience")
    ):
        if resume.years_of_experience is not None:
            return str(int(resume.years_of_experience))

    for link_key, link_val in resume.links.items():
        if link_key.lower() in label_lower and link_val:
            return link_val

    return None


class FormFiller:
    """Resolves ApplyFlowSpec fields using resume data, preferences, and LLM."""

    def __init__(self, llm: LLMProvider | None = None, *, dry_run: bool = True) -> None:
        self.llm = llm
        self.dry_run = dry_run

    async def fill_form(
        self,
        spec: ApplyFlowSpec,
        resume: CanonicalResume,
        *,
        preferences_json: dict[str, Any] | None = None,
        resume_path: str | None = None,
        job_title: str = "",
        job_description: str = "",
        session: Any | None = None,
        user_id: str | None = None,
    ) -> FilledFormPlan:
        """Prepare FormAnswers for an ApplyFlowSpec and flag any missing required inputs."""
        prefs = preferences_json or {}
        answers_map: dict[str, str | bool | list[str]] = {}
        field_sources: dict[str, str] = {}
        remaining_for_llm: list[FormField] = []
        unanswered_fields: list[str] = []

        for field in spec.fields:
            if field.field_type == "file":
                if resume_path:
                    answers_map[field.field_id] = resume_path
                    field_sources[field.field_id] = "resume_file"
                elif field.required:
                    unanswered_fields.append(field.label or field.field_id)
                    field_sources[field.field_id] = "unanswered"
                continue

            if field.current_value is not None and field.current_value.strip() != "":
                answers_map[field.field_id] = field.current_value
                field_sources[field.field_id] = "prefilled"
                continue

            if session is not None and user_id and (field.label or "").strip():
                mem_val = lookup_qa_memory(session, user_id, field.label)
                if mem_val is not None and str(mem_val).strip() != "":
                    answers_map[field.field_id] = _match_option(str(mem_val), field.options)
                    field_sources[field.field_id] = "qa_memory"
                    continue

            det_val = _deterministic_lookup(field, resume, prefs)
            if det_val is not None:
                answers_map[field.field_id] = det_val
                field_sources[field.field_id] = "profile"
                continue

            if field.required or field.field_type in ("text", "textarea", "number", "select", "radio"):
                remaining_for_llm.append(field)

        if remaining_for_llm and self.llm is not None:
            fields_payload = [
                {
                    "field_id": f.field_id,
                    "label": f.label,
                    "field_type": f.field_type,
                    "required": f.required,
                    "options": f.options,
                }
                for f in remaining_for_llm
            ]
            prompt = (
                f"Job Title: {job_title}\n"
                f"Job Description Snippet: {job_description[:1500]}\n\n"
                f"Candidate Resume:\n{resume.model_dump_json()}\n\n"
                f"Candidate Preferences:\n{json.dumps(prefs, ensure_ascii=False)}\n\n"
                f"Form Fields to Answer:\n{json.dumps(fields_payload, ensure_ascii=False)}"
            )
            llm_out = await self.llm.generate_json(
                prompt,
                _LLMFieldAnswers,
                system=_FORM_FILL_SYSTEM_PROMPT,
                temperature=0.1,
            )
            uncertain_set = set(llm_out.uncertain_field_ids)
            field_by_id = {f.field_id: f for f in remaining_for_llm}

            for field in remaining_for_llm:
                if field.field_id in uncertain_set:
                    if field.required:
                        unanswered_fields.append(field.label or field.field_id)
                        field_sources[field.field_id] = "unanswered"
                    continue
                raw_ans = llm_out.answers.get(field.field_id)
                if raw_ans is not None and str(raw_ans).strip() != "":
                    matched = _match_option(str(raw_ans), field_by_id[field.field_id].options)
                    answers_map[field.field_id] = matched
                    field_sources[field.field_id] = "llm"
                elif field.required:
                    unanswered_fields.append(field.label or field.field_id)
                    field_sources[field.field_id] = "unanswered"
        else:
            for field in remaining_for_llm:
                if field.required:
                    unanswered_fields.append(field.label or field.field_id)
                    field_sources[field.field_id] = "unanswered"

        return FilledFormPlan(
            answers=FormAnswers(
                job_url=spec.job_url,
                answers=answers_map,
                resume_path=resume_path,
                dry_run=self.dry_run,
            ),
            needs_human_input=len(unanswered_fields) > 0,
            unanswered_fields=unanswered_fields,
            field_sources=field_sources,
        )
