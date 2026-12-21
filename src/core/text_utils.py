"""Shared text normalization utilities (source-agnostic across job boards)."""

from __future__ import annotations

import re

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_BULLET_PREFIX_RE = re.compile(r"^[•▪▫‣◦●–—*]\s*|^\-\s+")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")
_BULLET_BLANK_LINE_RE = re.compile(r"(?m)^(- [^\n]+)\n\n+(?=- )")


def normalize_job_description(text: str | None) -> str:
    """Clean excessive whitespace, invisible chars, and inconsistent bullets.

    Safe to apply both during ingestion (new scans from any job board) and at
    API serialization time (for previously saved listings).
    """
    if not text:
        return ""

    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("\u00a0", " ")
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)

    normalized_lines: list[str] = []
    for raw_line in cleaned.split("\n"):
        line = _MULTI_SPACE_RE.sub(" ", raw_line).strip()
        if not line:
            normalized_lines.append("")
            continue
        if _BULLET_PREFIX_RE.match(line):
            item_body = _BULLET_PREFIX_RE.sub("", line).strip()
            normalized_lines.append(f"- {item_body}" if item_body else "")
        else:
            normalized_lines.append(line)

    result = "\n".join(normalized_lines)
    result = _EXCESS_NEWLINES_RE.sub("\n\n", result)
    # Keep consecutive bullet items tight without empty spacer lines
    result = _BULLET_BLANK_LINE_RE.sub(r"\1\n", result)
    # Run once more in case removing blank lines between bullets left extra gaps
    result = _EXCESS_NEWLINES_RE.sub("\n\n", result)
    return result.strip()
