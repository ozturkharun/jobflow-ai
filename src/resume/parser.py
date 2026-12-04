"""Universal resume text extraction and LLM-assisted canonical parsing."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from docx import Document
from pypdf import PdfReader

from src.llm.base import LLMProvider
from src.resume.schemas import CanonicalResume

SUPPORTED_RESUME_EXTENSIONS = {".pdf", ".docx", ".doc", ".txt", ".md"}

_PARSE_SYSTEM_PROMPT = (
    "You are a precise resume/CV parser. Extract structured information from the "
    "candidate's resume text without inventing or assuming facts that are not present. "
    "Preserve original language for titles/descriptions where appropriate, and normalize "
    "skills and links cleanly."
)


def _find_soffice() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def convert_doc_to_docx(
    path: str | Path, output_dir: str | Path | None = None
) -> Path:
    """Convert a legacy .doc file to .docx using headless LibreOffice."""
    src_path = Path(path).resolve()
    if not src_path.exists():
        raise FileNotFoundError(f"Resume file not found: {src_path}")

    soffice = _find_soffice()
    if not soffice:
        raise ValueError(
            "LibreOffice (soffice) is not installed; .doc conversion requires LibreOffice. "
            "(.doc dosyalarını dönüştürmek için sistemde LibreOffice kurulu olmalıdır.)"
        )

    target_dir = Path(output_dir).resolve() if output_dir else src_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        [
            soffice,
            "--headless",
            "--convert-to",
            "docx",
            "--outdir",
            str(target_dir),
            str(src_path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    out_path = target_dir / f"{src_path.stem}.docx"
    if proc.returncode != 0 or not out_path.exists():
        detail = (proc.stderr or proc.stdout or "").strip()
        raise ValueError(
            f"Failed to convert .doc to .docx via LibreOffice: {detail or 'unknown error'}"
        )
    return out_path


def _extract_docx_text(docx_path: Path) -> str:
    doc = Document(str(docx_path))
    parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(
                cell.text.strip() for cell in row.cells if cell.text.strip()
            )
            if row_text:
                parts.append(row_text)
    return "\n".join(parts)


def extract_resume_text(path: str | Path) -> str:
    """Extract plain text from a .pdf, .docx, .doc, .txt, or .md resume file."""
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
        try:
            reader = PdfReader(str(file_path))
            pages = [(page.extract_text() or "").strip() for page in reader.pages]
            text = "\n\n".join(p for p in pages if p)
        except Exception as exc:
            raise ValueError(
                f"Failed to read PDF file ({file_path.name}): {exc}"
            ) from exc
        if not text.strip():
            raise ValueError(
                "No extractable text found in PDF. Scanned or image-only PDFs "
                "cannot be parsed without OCR."
            )
    elif ext == ".doc":
        with tempfile.TemporaryDirectory() as tmp_dir:
            converted = convert_doc_to_docx(file_path, output_dir=tmp_dir)
            try:
                text = _extract_docx_text(converted)
            except Exception as exc:
                raise ValueError(
                    f"Failed to read converted Word file ({file_path.name}): {exc}"
                ) from exc
    else:
        try:
            text = _extract_docx_text(file_path)
        except Exception as exc:
            raise ValueError(
                f"Failed to read DOCX file ({file_path.name}): {exc}"
            ) from exc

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
