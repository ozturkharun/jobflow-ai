"""Universal resume text extraction and LLM-assisted canonical parsing."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from pypdf import PdfReader

from src.llm.base import LLMProvider
from src.resume.schemas import CanonicalResume

SUPPORTED_RESUME_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}

_PARSE_SYSTEM_PROMPT = (
    "You are a precise resume/CV parser. Extract structured information from the "
    "candidate's resume text without inventing or assuming facts that are not present. "
    "Preserve original language for titles/descriptions where appropriate, and normalize "
    "skills and links cleanly."
)


def extract_resume_text(path: str | Path) -> str:
    """Extract plain text from a .pdf, .docx, .txt, or .md resume file."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Resume file not found: {file_path}")

    ext = file_path.suffix.lower()
    if ext not in SUPPORTED_RESUME_EXTENSIONS:
        raise ValueError(
            f"Unsupported resume extension {ext!r}. "
            f"Supported: {sorted(SUPPORTED_RESUME_EXTENSIONS)}"
        )

    if ext in {".txt", ".md"}:
        text = file_path.read_text(encoding="utf-8", errors="replace").strip()
    elif ext == ".pdf":
        reader = PdfReader(str(file_path))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n\n".join(p for p in pages if p)
    else:
        doc = Document(str(file_path))
        parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(
                    cell.text.strip() for cell in row.cells if cell.text.strip()
                )
                if row_text:
                    parts.append(row_text)
        text = "\n".join(parts)

    if not text.strip():
        raise ValueError(f"Extracted resume text is empty for: {file_path}")
    return text


async def parse_resume_to_canonical(
    text: str, llm: LLMProvider
) -> CanonicalResume:
    """Parse raw resume text into a validated CanonicalResume via LLMProvider."""
    if not text.strip():
        raise ValueError("Cannot parse empty resume text.")

    prompt = (
        "Parse the following resume/CV text into the CanonicalResume JSON schema.\n\n"
        f"--- RESUME TEXT ---\n{text.strip()}\n--- END RESUME TEXT ---"
    )
    return await llm.generate_json(
        prompt, CanonicalResume, system=_PARSE_SYSTEM_PROMPT
    )
