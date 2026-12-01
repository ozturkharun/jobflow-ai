"""Persistent Q&A memory for recurring application form questions."""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import QAMemory


def normalize_question(label: str) -> str:
    """Normalize a form field label into a canonical lookup key."""
    cleaned = label.strip().lower().rstrip("*").strip()
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def lookup_qa_memory(
    session: Session, user_id: str, label: str
) -> str | None:
    """Look up a previously saved answer for `label` and increment usage_count."""
    key = normalize_question(label)
    if not key:
        return None
    row = session.scalars(
        select(QAMemory).where(
            QAMemory.user_id == user_id,
            QAMemory.question_key == key,
        )
    ).first()
    if row is None:
        return None
    row.usage_count = (row.usage_count or 0) + 1
    session.flush()
    return row.answer


def save_qa_memory(
    session: Session,
    user_id: str,
    label: str,
    answer: str,
    *,
    commit: bool = False,
) -> QAMemory:
    """Save or update a Q&A memory entry for `(user_id, normalize_question(label))`."""
    key = normalize_question(label)
    if not key:
        raise ValueError("Question label cannot be empty after normalization.")

    row = session.scalars(
        select(QAMemory).where(
            QAMemory.user_id == user_id,
            QAMemory.question_key == key,
        )
    ).first()
    if row is None:
        row = QAMemory(
            user_id=user_id,
            question_key=key,
            question_label=label.strip(),
            answer=answer,
            usage_count=1,
        )
        session.add(row)
    else:
        row.question_label = label.strip()
        row.answer = answer
        row.usage_count = (row.usage_count or 0) + 1

    session.flush()
    if commit:
        session.commit()
    return row
