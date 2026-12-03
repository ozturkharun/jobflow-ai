"""Internationalization (i18n) package exports."""

from src.i18n.translator import (
    DEFAULT_LOCALE,
    LOCALES_DIR,
    get_supported_locales,
    load_locale,
    t,
)

__all__ = [
    "DEFAULT_LOCALE",
    "LOCALES_DIR",
    "get_supported_locales",
    "load_locale",
    "t",
]
