"""Storage backend exports and factory."""

from __future__ import annotations

from src.config import AppSettings, get_settings
from src.storage.base import StorageBackend
from src.storage.local import LocalStorageBackend
from src.storage.supabase import SupabaseStorageBackend


def get_storage_backend(settings: AppSettings | None = None) -> StorageBackend:
    """Instantiate the configured StorageBackend."""
    cfg = settings or get_settings()
    if cfg.storage_backend == "supabase":
        return SupabaseStorageBackend()
    return LocalStorageBackend(base_dir=cfg.storage_local_dir)


__all__ = [
    "LocalStorageBackend",
    "StorageBackend",
    "SupabaseStorageBackend",
    "get_storage_backend",
]
