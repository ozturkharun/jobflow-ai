"""Persistent store for synced LinkedIn resume filenames per user."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_LINKEDIN_RESUMES_PATH = Path("data/linkedin_resumes.json")


class LinkedInResumeItem(BaseModel):
    """Metadata for a single resume stored on the user's LinkedIn account."""

    name: str
    uploaded_at: str = ""


class LinkedInResumesPayload(BaseModel):
    """Synced LinkedIn resume list and last sync timestamp for a user."""

    resumes: list[LinkedInResumeItem] = Field(default_factory=list)
    synced_at: str | None = None


def resolve_linkedin_resumes_path(path: Path | None = None) -> Path:
    if path is not None:
        return Path(path)
    env_path = (os.getenv("JOBFLOW_LINKEDIN_RESUMES_PATH") or "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_LINKEDIN_RESUMES_PATH


def _read_all_users(target: Path) -> dict[str, Any]:
    if not target.exists():
        return {}
    raw = target.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _dedupe_items(items: list[LinkedInResumeItem]) -> list[LinkedInResumeItem]:
    seen: set[str] = set()
    out: list[LinkedInResumeItem] = []
    for item in items:
        clean_name = item.name.strip()
        if not clean_name:
            continue
        key = clean_name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(
            LinkedInResumeItem(
                name=clean_name,
                uploaded_at=(item.uploaded_at or "").strip(),
            )
        )
    return out


def load_linkedin_resumes(
    user_id: str = "default_user",
    path: Path | None = None,
) -> LinkedInResumesPayload:
    target = resolve_linkedin_resumes_path(path)
    all_data = _read_all_users(target)
    user_entry = all_data.get(user_id)
    if not isinstance(user_entry, dict):
        return LinkedInResumesPayload()
    try:
        return LinkedInResumesPayload.model_validate(user_entry)
    except Exception:
        return LinkedInResumesPayload()


def save_linkedin_resumes(
    resumes: list[LinkedInResumeItem] | list[dict[str, str]] | list[str],
    user_id: str = "default_user",
    *,
    merge: bool = False,
    path: Path | None = None,
) -> LinkedInResumesPayload:
    target = resolve_linkedin_resumes_path(path)
    all_data = _read_all_users(target)

    incoming: list[LinkedInResumeItem] = []
    for r in resumes:
        if isinstance(r, LinkedInResumeItem):
            incoming.append(r)
        elif isinstance(r, dict):
            incoming.append(
                LinkedInResumeItem(
                    name=str(r.get("name") or ""),
                    uploaded_at=str(r.get("uploaded_at") or ""),
                )
            )
        elif isinstance(r, str):
            incoming.append(LinkedInResumeItem(name=r))

    if merge:
        existing = load_linkedin_resumes(user_id=user_id, path=target)
        combined = _dedupe_items([*incoming, *existing.resumes])
    else:
        combined = _dedupe_items(incoming)

    payload = LinkedInResumesPayload(
        resumes=combined,
        synced_at=datetime.now(timezone.utc).isoformat(),
    )
    all_data[user_id] = payload.model_dump(mode="json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(all_data, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload
