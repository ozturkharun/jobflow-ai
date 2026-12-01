"""Protocol for pluggable file storage backends (local disk or cloud)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class StorageBackend(Protocol):
    """Contract for saving, reading, and checking stored binary artifacts."""

    def save_bytes(self, key: str, data: bytes) -> str:
        """Persist `data` under `key` and return its resolved location/URI."""
        ...

    def read_bytes(self, key: str) -> bytes:
        """Read and return raw bytes stored at `key`."""
        ...

    def exists(self, key: str) -> bool:
        """Return True if an artifact exists for `key`."""
        ...
