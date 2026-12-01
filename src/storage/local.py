"""Local filesystem StorageBackend implementation."""

from __future__ import annotations

from pathlib import Path


class LocalStorageBackend:
    """Stores artifacts under a local base directory with path-traversal protection."""

    def __init__(self, base_dir: str | Path = "./data/files") -> None:
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_key(self, key: str) -> Path:
        clean_key = key.lstrip("/\\")
        target = (self.base_dir / clean_key).resolve()
        if target != self.base_dir and self.base_dir not in target.parents:
            raise ValueError(f"Unsafe storage key outside base_dir: {key!r}")
        return target

    def save_bytes(self, key: str, data: bytes) -> str:
        """Write `data` to `base_dir / key` and return the file path string."""
        target = self._resolve_key(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return str(target)

    def read_bytes(self, key: str) -> bytes:
        """Read bytes from `base_dir / key`."""
        target = self._resolve_key(key)
        if not target.exists():
            raise FileNotFoundError(f"Stored object not found: {key!r}")
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        """Return True if `base_dir / key` exists."""
        return self._resolve_key(key).exists()
