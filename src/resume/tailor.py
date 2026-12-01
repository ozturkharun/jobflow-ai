"""Per-job resume tailoring and ATS-friendly PDF generation."""

from __future__ import annotations

from io import BytesIO
import json

from pydantic import BaseModel, Field
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import CandidateProfile, Job, ResumeVersion
from src.llm.base import LLMProvider
from src.resume.schemas import CanonicalResume, ExperienceEntry
from src.storage.base import StorageBackend

_TAILOR_SYSTEM_PROMPT = (
    "You are an expert ATS resume editor. Tailor the candidate's summary, highlighted skills, "
    "and experience bullet points to emphasize alignment with the target job posting. "
    "STRICT RULE: Use ONLY factual skills, roles, companies, and achievements present in the "
    "candidate's CanonicalResume. NEVER fabricate skills, experience, or credentials."
)


class TailoredResumeContent(BaseModel):
    """Structured tailored resume sections grounded in CanonicalResume."""

    summary: str = ""
    highlighted_skills: list[str] = Field(default_factory=list)
    tailored_experiences: list[ExperienceEntry] = Field(default_factory=list)
    notes: str = ""


def render_resume_pdf(
    canonical: CanonicalResume, tailored: TailoredResumeContent | None = None
) -> bytes:
    """Render an ATS-friendly single-column PDF resume and return raw PDF bytes."""
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=48,
        rightMargin=48,
        topMargin=42,
        bottomMargin=42,
    )
    styles = getSampleStyleSheet()
    story: list = []

    name = canonical.full_name or "Candidate Resume"
    story.append(Paragraph(f"<b>{name}</b>", styles["Title"]))
    contact_parts = [p for p in (canonical.email, canonical.phone, canonical.location) if p]
    if contact_parts:
        story.append(Paragraph(" | ".join(contact_parts), styles["Normal"]))
    story.append(Spacer(1, 10))

    summary_text = (tailored.summary if tailored and tailored.summary else canonical.summary) or ""
    if summary_text:
        story.append(Paragraph("<b>Summary</b>", styles["Heading2"]))
        story.append(Paragraph(summary_text, styles["Normal"]))
        story.append(Spacer(1, 8))

    skills = (
        tailored.highlighted_skills
        if tailored and tailored.highlighted_skills
        else canonical.skills
    )
    if skills:
        story.append(Paragraph("<b>Skills</b>", styles["Heading2"]))
        story.append(Paragraph(", ".join(skills), styles["Normal"]))
        story.append(Spacer(1, 8))

    experiences = (
        tailored.tailored_experiences
        if tailored and tailored.tailored_experiences
        else canonical.experiences
    )
    if experiences:
        story.append(Paragraph("<b>Experience</b>", styles["Heading2"]))
        for exp in experiences:
            header = f"<b>{exp.title}</b> — {exp.company}"
            dates = " - ".join(d for d in (exp.start_date, exp.end_date) if d)
            if dates:
                header += f" ({dates})"
            story.append(Paragraph(header, styles["Normal"]))
            for hl in exp.highlights:
                story.append(Paragraph(f"• {hl}", styles["Normal"]))
            story.append(Spacer(1, 6))

    if canonical.education:
        story.append(Paragraph("<b>Education</b>", styles["Heading2"]))
        for edu in canonical.education:
            line = f"{edu.degree} {edu.field_of_study} — {edu.institution}".strip()
            story.append(Paragraph(line, styles["Normal"]))

    doc.build(story)
    return buf.getvalue()


async def tailor_resume_for_job(
    session: Session,
    llm: LLMProvider,
    storage: StorageBackend,
    user_id: str,
    job_id: int,
    *,
    commit: bool = True,
) -> ResumeVersion:
    """Tailor confirmed CanonicalResume for a specific job, save PDF, and create ResumeVersion."""
    profile = session.scalars(
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user_id)
        .order_by(CandidateProfile.id.asc())
    ).first()
    if profile is None or not profile.is_confirmed:
        raise ValueError(f"Confirmed CandidateProfile required for user_id={user_id!r}.")

    job = session.get(Job, job_id)
    if job is None or job.user_id != user_id:
        raise ValueError(f"Job {job_id} not found for user_id={user_id!r}.")

    canonical = CanonicalResume.model_validate(profile.parsed_resume_json or {})
    prompt = (
        f"Candidate CanonicalResume:\n{canonical.model_dump_json()}\n\n"
        f"Target Job:\nTitle: {job.title}\nCompany: {job.company_name}\n"
        f"Description:\n{(job.description or '')[:5000]}"
    )
    tailored = await llm.generate_json(
        prompt,
        TailoredResumeContent,
        system=_TAILOR_SYSTEM_PROMPT,
        temperature=0.1,
    )

    pdf_bytes = render_resume_pdf(canonical, tailored)
    storage_key = f"resumes/{user_id}/job_{job_id}_tailored.pdf"
    saved_path = storage.save_bytes(storage_key, pdf_bytes)

    content_payload = canonical.model_dump()
    content_payload["tailored"] = tailored.model_dump()

    resume_version = ResumeVersion(
        user_id=user_id,
        candidate_profile_id=profile.id,
        job_id=job.id,
        name=f"tailored_job_{job.id}",
        is_tailored=True,
        content_json=content_payload,
        pdf_path=saved_path,
    )
    session.add(resume_version)
    session.flush()
    if commit:
        session.commit()
    return resume_version
