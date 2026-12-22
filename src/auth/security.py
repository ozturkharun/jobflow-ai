"""Password hashing (PBKDF2-HMAC-SHA256), JWT secret management, and rate limiting."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import hmac
import os
from pathlib import Path
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from src.config import AppSettings, get_settings

_PBKDF2_ITERATIONS = 200_000
_INSECURE_DEFAULT_SECRET = "change-me-in-production"
SESSION_COOKIE_NAME = "jobflow_session"


def _resolve_jwt_secret_path() -> Path:
    env_path = (os.getenv("JOBFLOW_JWT_SECRET_PATH") or "").strip()
    if env_path:
        return Path(env_path)
    return Path("data/.jwt_secret")


def get_or_create_jwt_secret(settings: AppSettings | None = None) -> str:
    """Return a strong JWT secret, auto-generating and persisting one if unset/default."""
    cfg = settings or get_settings()
    configured = (cfg.jwt_secret or "").strip()
    if configured and configured != _INSECURE_DEFAULT_SECRET:
        return configured

    secret_path = _resolve_jwt_secret_path()
    if secret_path.exists():
        stored = secret_path.read_text(encoding="utf-8").strip()
        if len(stored) >= 32 and stored != _INSECURE_DEFAULT_SECRET:
            return stored

    generated = secrets.token_hex(32)
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    secret_path.write_text(generated, encoding="utf-8")
    try:
        os.chmod(secret_path, 0o600)
    except OSError:
        pass
    return generated


class LoginRateLimiter:
    """In-memory brute-force protection for password login attempts."""

    def __init__(self, *, max_attempts: int = 5, window_seconds: int = 300) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _prune(self, key: str, now: float) -> list[float]:
        cutoff = now - self.window_seconds
        recent = [ts for ts in self._failures.get(key, []) if ts >= cutoff]
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return recent

    def is_blocked(self, key: str) -> bool:
        return len(self._prune(key, time.monotonic())) >= self.max_attempts

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        recent = self._prune(key, now)
        recent.append(now)
        self._failures[key] = recent

    def clear(self, key: str) -> None:
        self._failures.pop(key, None)


def hash_password(password: str) -> str:
    """Hash a plaintext password using PBKDF2-HMAC-SHA256 with a random salt."""
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, iter_str, salt_hex, digest_hex = stored_hash.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iter_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False

    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(actual, expected)


def create_access_token(
    user_id: str,
    *,
    email: str = "",
    settings: AppSettings | None = None,
) -> str:
    """Create a signed HS256 JWT access token for the given user_id."""
    cfg = settings or get_settings()
    secret = get_or_create_jwt_secret(cfg)
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": user_id,
        "email": email,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=cfg.jwt_expire_minutes)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=cfg.jwt_algorithm)


def decode_access_token(
    token: str,
    *,
    settings: AppSettings | None = None,
) -> dict[str, Any]:
    """Decode and validate a JWT access token."""
    cfg = settings or get_settings()
    secret = get_or_create_jwt_secret(cfg)
    return jwt.decode(token, secret, algorithms=[cfg.jwt_algorithm])
