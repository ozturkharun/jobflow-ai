"""FastAPI authentication dependencies for none, local_jwt, cookie, and supabase modes."""

from __future__ import annotations

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.auth.security import SESSION_COOKIE_NAME, decode_access_token
from src.config import get_settings
from src.system_settings import load_system_runtime_settings

_bearer_scheme = HTTPBearer(auto_error=False)


def verify_supabase_token(token: str) -> str:
    """Hook for Supabase JWT verification (implemented in Phase 4)."""
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Supabase auth verification will be enabled in Phase 4.",
    )


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> str:
    """Resolve the active user_id according to AUTH_MODE and runtime security_mode."""
    settings = get_settings()
    runtime_sys = load_system_runtime_settings()
    password_enforced = bool(
        runtime_sys is not None and runtime_sys.security_mode == "password"
    )

    if settings.auth_mode == "none" and not password_enforced:
        return "default_user"

    token = ""
    if credentials is not None and credentials.credentials:
        token = credentials.credentials
    else:
        token = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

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
