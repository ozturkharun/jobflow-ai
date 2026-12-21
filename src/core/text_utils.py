"""Shared text normalization utilities (source-agnostic across job boards)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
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


_TR_CHARS_RE = re.compile(r"[ğüşıöçĞÜŞİÖÇ]")
_TR_STOPWORDS = frozenset(
    {
        "ve", "ile", "için", "bir", "deneyim", "deneyimi", "aranmaktadır",
        "sorumluluklar", "nitelikler", "pozisyon", "ekip", "çalışma",
        "olarak", "bilgisi", "tercihen", "alanında", "olan", "iş", "en",
        "yıl", "üzeri", "kadar", "olarak", "yönetimi", "analiz",
    }
)
_EN_STOPWORDS = frozenset(
    {
        "the", "and", "with", "for", "you", "will", "our", "your",
        "experience", "responsibilities", "requirements", "qualifications",
        "skills", "team", "work", "role", "working", "strong", "years",
        "knowledge", "ability", "preferred", "looking", "about",
    }
)


def detect_text_language(text: str | None) -> str | None:
    """Lightweight deterministic language detection ('tr', 'en', or None)."""
    cleaned = normalize_job_description(text)
    if len(cleaned) < 25:
        return None

    tr_char_count = len(_TR_CHARS_RE.findall(cleaned))
    words = re.findall(r"[A-Za-zÇĞİÖŞÜçğıöşü']+", cleaned.casefold())
    tr_word_hits = sum(1 for w in words if w in _TR_STOPWORDS)
    en_word_hits = sum(1 for w in words if w in _EN_STOPWORDS)

    tr_score = tr_word_hits + (2 if tr_char_count >= 5 else (1 if tr_char_count >= 2 else 0))
    en_score = en_word_hits

    if tr_score >= 3 and tr_score > en_score:
        return "tr"
    if en_score >= 3 and en_score > tr_score:
        return "en"
    if tr_char_count >= 5 and en_score < 2:
        return "tr"
    return None


_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})(?=$|\D)")
_RELATIVE_AMOUNT_RE = re.compile(
    r"(\d+)\s*(minute|minutes|min|dakika|hour|hours|hr|saat|day|days|gün|week|weeks|hafta|month|months|ay)\b",
    re.IGNORECASE,
)


def parse_posted_date(
    raw_text: str | None,
    *,
    reference_dt: datetime | None = None,
) -> str | None:
    """Parse an ISO date or EN/TR relative posted-at string into 'YYYY-MM-DD'."""
    if not raw_text:
        return None
    cleaned = raw_text.strip()
    if not cleaned:
        return None

    iso_match = _ISO_DATE_RE.search(cleaned)
    if iso_match:
        try:
            return datetime.strptime(iso_match.group(1), "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass

    ref = reference_dt or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    lower = cleaned.casefold()

    if any(tok in lower for tok in ("just now", "az önce", "today", "bugün")):
        return ref.date().isoformat()
    if any(tok in lower for tok in ("yesterday", "dün")):
        return (ref - timedelta(days=1)).date().isoformat()

    rel_match = _RELATIVE_AMOUNT_RE.search(lower)
    if rel_match:
        amount = int(rel_match.group(1))
        unit = rel_match.group(2)
        if unit in ("minute", "minutes", "min", "dakika", "hour", "hours", "hr", "saat"):
            return ref.date().isoformat()
        if unit in ("day", "days", "gün"):
            return (ref - timedelta(days=amount)).date().isoformat()
        if unit in ("week", "weeks", "hafta"):
            return (ref - timedelta(days=amount * 7)).date().isoformat()
        if unit in ("month", "months", "ay"):
            return (ref - timedelta(days=amount * 30)).date().isoformat()

    return None


