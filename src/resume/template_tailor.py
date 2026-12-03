"""Design-preserving DOCX template tailoring with PDF page-count guard."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from docx import Document
from pydantic import BaseModel, Field
from pypdf import PdfReader

from src.llm.base import LLMProvider

_TEMPLATE_TAILOR_SYSTEM = (
    "You are an expert ATS resume editor. Rewrite ONLY the requested text slots of a "
    "resume to highlight relevance to the target job posting. "
    "STRICT RULES: "
    "(1) Use ONLY factual skills, roles, companies, dates, and achievements already present in the resume. "
    "NEVER fabricate skills, companies, titles, or metrics. "
    "(2) Keep each rewritten slot within ±15% of its original `char_len` to preserve page layout. "
    "(3) Return only slot_ids that need tailoring."
)


class DocxSlot(BaseModel):
    """Single editable paragraph slot extracted from a DOCX document."""

    slot_id: str
    text: str
    char_len: int


class _DocxSlotUpdates(BaseModel):
    """Structured LLM response mapping slot_id to tailored text."""

    updates: dict[str, str] = Field(default_factory=dict)
    notes: str = ""


def extract_docx_slots(docx_bytes: bytes) -> list[DocxSlot]:
    """Extract all non-empty body and table-cell paragraphs in document order."""
    doc = Document(BytesIO(docx_bytes))
    slots: list[DocxSlot] = []

    for p_idx, para in enumerate(doc.paragraphs):
        if para.text.strip():
            slots.append(
                DocxSlot(slot_id=f"p_{p_idx}", text=para.text, char_len=len(para.text))
            )

    for t_idx, table in enumerate(doc.tables):
        for r_idx, row in enumerate(table.rows):
            for c_idx, cell in enumerate(row.cells):
                for p_idx, para in enumerate(cell.paragraphs):
                    if para.text.strip():
                        slots.append(
                            DocxSlot(
                                slot_id=f"t_{t_idx}_{r_idx}_{c_idx}_{p_idx}",
                                text=para.text,
                                char_len=len(para.text),
                            )
                        )
    return slots


def _update_paragraph_preserve_style(paragraph, new_text: str) -> None:
    """Write `new_text` into the first non-empty run while preserving run/paragraph styling."""
    runs = list(paragraph.runs)
    if not runs:
        paragraph.text = new_text
        return

    target_idx = 0
    for idx, run in enumerate(runs):
        if run.text:
            target_idx = idx
            break

    runs[target_idx].text = new_text
    for idx, run in enumerate(runs):
        if idx != target_idx:
            run.text = ""


def apply_docx_slots(docx_bytes: bytes, updates: dict[str, str]) -> bytes:
    """Apply slot text updates in-place on a DOCX while preserving XML formatting."""
    doc = Document(BytesIO(docx_bytes))

    for p_idx, para in enumerate(doc.paragraphs):
        slot_id = f"p_{p_idx}"
        if slot_id in updates:
            _update_paragraph_preserve_style(para, updates[slot_id])

    for t_idx, table in enumerate(doc.tables):
        for r_idx, row in enumerate(table.rows):
            for c_idx, cell in enumerate(row.cells):
                for p_idx, para in enumerate(cell.paragraphs):
                    slot_id = f"t_{t_idx}_{r_idx}_{c_idx}_{p_idx}"
                    if slot_id in updates:
                        _update_paragraph_preserve_style(para, updates[slot_id])

    out = BytesIO()
    doc.save(out)
    return out.getvalue()


def convert_docx_to_pdf_bytes(docx_bytes: bytes) -> bytes | None:
    """Convert DOCX bytes to PDF bytes via headless LibreOffice; return None if unavailable."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None

    with TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        in_path = tmp_path / "resume.docx"
        in_path.write_bytes(docx_bytes)
        subprocess.run(
            [
                soffice,
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(tmp_path),
                str(in_path),
            ],
            check=False,
            capture_output=True,
            timeout=60,
        )
        out_pdf = tmp_path / "resume.pdf"
        if out_pdf.exists():
            return out_pdf.read_bytes()
    return None


def get_pdf_page_count(pdf_bytes: bytes) -> int:
    """Return the number of pages in a PDF byte payload."""
    reader = PdfReader(BytesIO(pdf_bytes))
    return len(reader.pages)


def convert_pdf_to_docx_bytes(pdf_bytes: bytes) -> bytes | None:
    """Convert PDF bytes to DOCX bytes using pdf2docx if installed; else return None."""
    try:
        from pdf2docx import Converter  # type: ignore[import-not-found]
    except ImportError:
        return None

    with TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        in_pdf = tmp_path / "input.pdf"
        out_docx = tmp_path / "output.docx"
        in_pdf.write_bytes(pdf_bytes)
        try:
            cv = Converter(str(in_pdf))
            cv.convert(str(out_docx))
            cv.close()
            if out_docx.exists():
                return out_docx.read_bytes()
        except Exception:
            return None
    return None


async def tailor_docx_template_with_page_guard(
    docx_bytes: bytes,
    job_title: str,
    job_company: str,
    job_description: str,
    llm: LLMProvider,
    *,
    target_pages: int | None = None,
    max_adjust_rounds: int = 2,
) -> tuple[bytes, bytes | None, int | None, dict[str, str]]:
    """Tailor DOCX slots via LLM and iteratively adjust length if PDF page count drifts."""
    slots = extract_docx_slots(docx_bytes)
    slots_payload = [s.model_dump() for s in slots]

    prompt = (
        f"Target Job:\nTitle: {job_title}\nCompany: {job_company}\n"
        f"Description:\n{(job_description or '')[:4500]}\n\n"
        f"Original Resume Slots (keep each updated slot within ±15% of its char_len):\n"
        f"{json.dumps(slots_payload, ensure_ascii=False)}"
    )
    llm_res = await llm.generate_json(
        prompt,
        _DocxSlotUpdates,
        system=_TEMPLATE_TAILOR_SYSTEM,
        temperature=0.1,
    )
    updates = dict(llm_res.updates)
    tailored_docx = apply_docx_slots(docx_bytes, updates)
    pdf_bytes = convert_docx_to_pdf_bytes(tailored_docx)
    actual_pages = get_pdf_page_count(pdf_bytes) if pdf_bytes is not None else None

    if (
        pdf_bytes is not None
        and target_pages is not None
        and actual_pages is not None
        and actual_pages != target_pages
    ):
        for _ in range(max_adjust_rounds):
            direction = "kısalt" if actual_pages > target_pages else "uzat"
            adjust_prompt = (
                f"Hedef {target_pages} sayfa, şu an {actual_pages} sayfa çıktı; "
                f"metinleri ~%15 {direction}.\n\n"
                f"Original Slots:\n{json.dumps(slots_payload, ensure_ascii=False)}\n\n"
                f"Current Updates:\n{json.dumps(updates, ensure_ascii=False)}"
            )
            adj_res = await llm.generate_json(
                adjust_prompt,
                _DocxSlotUpdates,
                system=_TEMPLATE_TAILOR_SYSTEM,
                temperature=0.1,
            )
            if adj_res.updates:
                updates = dict(adj_res.updates)
                tailored_docx = apply_docx_slots(docx_bytes, updates)
            pdf_bytes = convert_docx_to_pdf_bytes(tailored_docx)
            if pdf_bytes is None:
                actual_pages = None
                break
            actual_pages = get_pdf_page_count(pdf_bytes)
            if actual_pages == target_pages:
                break

    return tailored_docx, pdf_bytes, actual_pages, updates
