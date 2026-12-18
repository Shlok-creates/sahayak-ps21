"""JWT issuance and verification using PyJWT."""

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

import jwt

from app.config import get_settings

ALGORITHM = "HS256"
ACCESS_TOKEN_HOURS = 8
SECURITY_TOKEN_MINUTES = 10


def _get_jwt_secret() -> str:
    secret = get_settings().jwt_secret.strip()
    if not secret:
        raise RuntimeError("JWT_SECRET environment variable must be configured and non-empty.")
    return secret


def create_access_token(user_id: uuid.UUID, role: str, token_version: int) -> str:
    """Create an 8-hour session JWT for an authenticated user."""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "token_version": token_version,
        "iat": now,
        "exp": now + timedelta(hours=ACCESS_TOKEN_HOURS),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=ALGORITHM)


def create_security_token(user_id: uuid.UUID, role: str, token_version: int) -> str:
    """Create a 10-minute Security Mode JWT with security=True claim."""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "token_version": token_version,
        "security": True,
        "iat": now,
        "exp": now + timedelta(minutes=SECURITY_TOKEN_MINUTES),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=ALGORITHM)


def decode_token(token: str) -> dict[str, Any]:
    """Decode and validate a signed JWT."""
    return jwt.decode(token, _get_jwt_secret(), algorithms=[ALGORITHM])
