"""Per-job resume tailoring and ATS-friendly PDF generation."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel, Field
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import CandidateProfile, Job, ResumeVersion
from src.llm.base import LLMProvider
from src.resume.naming import suggest_resume_name
from src.resume.parser import convert_doc_to_docx
from src.resume.schemas import CanonicalResume, ExperienceEntry
from src.resume.template_tailor import (
    convert_pdf_to_docx_bytes,
    get_pdf_page_count,
    tailor_docx_template_with_page_guard,
)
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

    from xml.sax.saxutils import escape as _xml_escape

    name = _xml_escape(canonical.full_name or "Candidate Resume")
    story.append(Paragraph(f"<b>{name}</b>", styles["Title"]))
    contact_parts = [_xml_escape(p) for p in (canonical.email, canonical.phone, canonical.location) if p]
    if contact_parts:
        story.append(Paragraph(" | ".join(contact_parts), styles["Normal"]))
    story.append(Spacer(1, 10))

    summary_text = _xml_escape((tailored.summary if tailored and tailored.summary else canonical.summary) or "")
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
        story.append(Paragraph(_xml_escape(", ".join(skills)), styles["Normal"]))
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


def _load_source_bytes(
    source_path: str | None, storage: StorageBackend
) -> bytes | None:
    """Read template bytes from StorageBackend or local filesystem if available."""
    if not source_path:
        return None
    if hasattr(storage, "base_dir"):
        try:
            rel = Path(source_path).resolve().relative_to(storage.base_dir).as_posix()
            if storage.exists(rel):
                return storage.read_bytes(rel)
        except ValueError:
            pass
    try:
        if storage.exists(source_path):
            return storage.read_bytes(source_path)
    except (ValueError, FileNotFoundError):
        pass
    p = Path(source_path)
    if p.is_file():
        return p.read_bytes()
    return None


async def tailor_resume_for_job(
    session: Session,
    llm: LLMProvider,
    storage: StorageBackend,
    user_id: str,
    job_id: int,
    *,
    commit: bool = True,
) -> ResumeVersion:
    """Tailor confirmed CanonicalResume for a specific job, preserving template design when available."""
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
    existing_names = list(
        session.scalars(
            select(ResumeVersion.name).where(ResumeVersion.user_id == user_id)
        ).all()
    )
    version_name = suggest_resume_name(
        canonical,
        profile.raw_cv_path,
        existing_names,
        job_company=job.company_name,
    )

    base_rv = session.scalars(
        select(ResumeVersion)
        .where(
            ResumeVersion.user_id == user_id,
            ResumeVersion.is_tailored.is_(False),
        )
        .order_by(ResumeVersion.id.desc())
    ).first()
    source_path = (
        (base_rv.source_file_path or base_rv.pdf_path) if base_rv else None
    ) or profile.raw_cv_path
    target_pages = base_rv.page_count if base_rv else None

    template_bytes = _load_source_bytes(source_path, storage)
    docx_bytes: bytes | None = None
    if template_bytes and source_path:
        ext = Path(source_path).suffix.lower()
        if ext == ".docx":
            docx_bytes = template_bytes
        elif ext == ".doc":
            with TemporaryDirectory() as tmp_dir:
                tmp_doc = Path(tmp_dir) / "source.doc"
                tmp_doc.write_bytes(template_bytes)
                try:
                    converted_path = convert_doc_to_docx(tmp_doc, Path(tmp_dir))
                    docx_bytes = converted_path.read_bytes()
                except ValueError:
                    docx_bytes = None
        elif ext == ".pdf":
            if target_pages is None:
                try:
                    target_pages = get_pdf_page_count(template_bytes)
                except Exception:
                    pass
            docx_bytes = convert_pdf_to_docx_bytes(template_bytes)

    content_payload = canonical.model_dump()
    artifact_path: str
    saved_source_path: str | None = source_path
    actual_pages: int | None = None

    if docx_bytes is not None:
        (
            tailored_docx,
            pdf_bytes,
            actual_pages,
            slot_updates,
        ) = await tailor_docx_template_with_page_guard(
            docx_bytes,
            job.title,
            job.company_name,
            job.description or "",
            llm,
            target_pages=target_pages,
        )
        saved_docx_path = storage.save_bytes(
            f"resumes/{user_id}/job_{job_id}_tailored.docx", tailored_docx
        )
        saved_source_path = saved_docx_path
        if pdf_bytes is not None:
            artifact_path = storage.save_bytes(
                f"resumes/{user_id}/job_{job_id}_tailored.pdf", pdf_bytes
            )
        else:
            artifact_path = saved_docx_path
            actual_pages = target_pages
        content_payload["tailored_slots"] = slot_updates
    else:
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
        artifact_path = storage.save_bytes(
            f"resumes/{user_id}/job_{job_id}_tailored.pdf", pdf_bytes
        )
        try:
            actual_pages = get_pdf_page_count(pdf_bytes)
        except Exception:
            actual_pages = None
        content_payload["tailored"] = tailored.model_dump()

    resume_version = ResumeVersion(
        user_id=user_id,
        candidate_profile_id=profile.id,
        job_id=job.id,
        name=version_name,
        is_tailored=True,
        content_json=content_payload,
        pdf_path=artifact_path,
        source_file_path=saved_source_path,
        page_count=actual_pages,
    )
    session.add(resume_version)
    session.flush()
    if commit:
        session.commit()
    return resume_version
