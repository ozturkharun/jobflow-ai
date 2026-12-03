"""Smart iterative naming for base and tailored CV versions."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from src.resume.schemas import CanonicalResume

_PREFIX_NUM_RE = re.compile(r"^\d{6,}[_-]+")


def _clean_filename_stem(filename: str | None) -> str:
    if not filename:
        return ""
    stem = Path(filename).stem.strip()
    stem = _PREFIX_NUM_RE.sub("", stem)
    stem = re.sub(r"[_-]+", " ", stem).strip()
    return re.sub(r"\s+", " ", stem)


def suggest_resume_name(
    canonical: CanonicalResume | None,
    filename: str | None,
    existing_names: Iterable[str],
    *,
    job_company: str | None = None,
) -> str:
    """Infer a clean, unique CV name (`<role> [— <company>] [v2/v3...]`)."""
    base = ""
    if canonical is not None and canonical.experiences:
        first_title = (canonical.experiences[0].title or "").strip()
        if first_title:
            base = first_title

    if not base:
        base = _clean_filename_stem(filename)

    if not base and canonical is not None:
        full_name = (canonical.full_name or "").strip()
        if full_name:
            base = full_name

    if not base:
        base = "CV"

    company = (job_company or "").strip()
    candidate = f"{base} — {company}" if company else base

    existing_lower = {
        name.strip().lower() for name in existing_names if name and name.strip()
    }
    if candidate.lower() not in existing_lower:
        return candidate

    version = 2
    while f"{candidate} v{version}".lower() in existing_lower:
        version += 1
    return f"{candidate} v{version}"
