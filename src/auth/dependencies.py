"""FastAPI authentication dependencies for none, local_jwt, and supabase modes."""

from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.auth.security import decode_access_token
from src.config import get_settings

_bearer_scheme = HTTPBearer(auto_error=False)


def verify_supabase_token(token: str) -> str:
    """Hook for Supabase JWT verification (implemented in Phase 4)."""
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Supabase auth verification will be enabled in Phase 4.",
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> str:
    """Resolve the active user_id according to AUTH_MODE."""
    settings = get_settings()

    if settings.auth_mode == "none":
        return "default_user"

    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    if settings.auth_mode == "supabase":
        return verify_supabase_token(token)

    try:
        payload = decode_access_token(token, settings=settings)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = payload.get("sub")
    if not isinstance(user_id, str) or not user_id.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing valid 'sub' claim.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user_id
