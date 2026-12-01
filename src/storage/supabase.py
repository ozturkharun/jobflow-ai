"""Supabase Storage backend stub (to be implemented in Phase 4)."""

from __future__ import annotations


class SupabaseStorageBackend:
    """Placeholder for Supabase Storage bucket integration (Phase 4)."""

    def __init__(
        self,
        *,
        supabase_url: str = "",
        service_key: str = "",
        bucket: str = "jobflow-artifacts",
    ) -> None:
        self.supabase_url = supabase_url
        self.service_key = service_key
        self.bucket = bucket

    def save_bytes(self, key: str, data: bytes) -> str:
        raise NotImplementedError(
            "SupabaseStorageBackend will be implemented in Phase 4."
        )

    def read_bytes(self, key: str) -> bytes:
        raise NotImplementedError(
            "SupabaseStorageBackend will be implemented in Phase 4."
        )

    def exists(self, key: str) -> bool:
        raise NotImplementedError(
            "SupabaseStorageBackend will be implemented in Phase 4."
        )
