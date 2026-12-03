"""Lightweight JSON-backed i18n translator with English fallback."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_LOCALE = "en"
LOCALES_DIR = Path(__file__).resolve().parent / "locales"
_SAFE_LANG_RE = re.compile(r"^[a-z0-9_-]{1,16}$")


def _normalize_lang(lang: str | None) -> str:
    if not lang:
        return DEFAULT_LOCALE
    cleaned = lang.strip().lower().split(",")[0].split(";")[0].strip()
    cleaned = cleaned.replace("_", "-").split("-")[0]
    if _SAFE_LANG_RE.match(cleaned):
        return cleaned
    return DEFAULT_LOCALE


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(base)
    for key, value in override.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


@lru_cache(maxsize=16)
def _read_raw_locale(path_str: str) -> dict[str, Any]:
    raw = json.loads(Path(path_str).read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


def get_supported_locales(locales_dir: Path | None = None) -> list[dict[str, str]]:
    """Auto-discover `*.json` locales and return `[{'code': ..., 'name': ...}]`."""
    directory = locales_dir or LOCALES_DIR
    if not directory.exists():
        return [{"code": DEFAULT_LOCALE, "name": "English"}]

    locales: list[dict[str, str]] = []
    for file_path in sorted(directory.glob("*.json")):
        try:
            data = _read_raw_locale(str(file_path))
        except Exception:
            continue
        meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
        code = str(meta.get("code") or file_path.stem).strip().lower()
        name = str(meta.get("name") or code.upper()).strip()
        locales.append({"code": code, "name": name})

    locales.sort(key=lambda item: (0 if item["code"] == DEFAULT_LOCALE else 1, item["code"]))
    return locales


def load_locale(
    lang: str = DEFAULT_LOCALE, *, locales_dir: Path | None = None
) -> dict[str, Any]:
    """Load `lang` messages merged over `en.json` fallback."""
    directory = locales_dir or LOCALES_DIR
    en_path = directory / f"{DEFAULT_LOCALE}.json"
    base_data = _read_raw_locale(str(en_path)) if en_path.exists() else {}

    normalized = _normalize_lang(lang)
    if normalized == DEFAULT_LOCALE:
        return deepcopy(base_data)

    target_path = directory / f"{normalized}.json"
    if not target_path.exists():
        return deepcopy(base_data)

    override_data = _read_raw_locale(str(target_path))
    return _deep_merge(base_data, override_data)


def t(key: str, lang: str = DEFAULT_LOCALE, **kwargs: Any) -> str:
    """Translate a dot-separated key for `lang` with optional `.format(**kwargs)`."""
    data = load_locale(lang)
    current: Any = data
    for part in key.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return key

    if not isinstance(current, str):
        return key

    if not kwargs:
        return current

    try:
        return current.format(**kwargs)
    except (KeyError, ValueError):
        return current
