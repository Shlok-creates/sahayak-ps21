"""FastAPI authentication, session enforcement, and Security Mode dependencies."""

from typing import Any
import uuid

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User, UserRole
from app.security.tokens import decode_token

bearer_scheme = HTTPBearer(auto_error=False)


class AccountDeactivatedError(Exception):
    """Raised when a deactivated user attempts to use an endpoint."""


def get_auth_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> tuple[User, dict[str, Any]]:
    """Validate Bearer JWT, load User from DB on every request, and enforce active/token_version."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    try:
        payload = decode_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        ) from exc

    sub = payload.get("sub")
    token_version = payload.get("token_version")
    if not sub or token_version is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    try:
        user_id = uuid.UUID(str(sub))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject",
        ) from exc

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )

    if not user.is_active:
        raise AccountDeactivatedError()

    if int(token_version) != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been invalidated",
        )

    return user, payload


def get_current_user(
    auth: tuple[User, dict[str, Any]] = Depends(get_auth_context),
) -> User:
    """Return the authenticated active User."""
    return auth[0]


def require_super_admin(user: User = Depends(get_current_user)) -> User:
    """Require role == super_admin."""
    if user.role != UserRole.SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Admin privileges required",
        )
    return user


def require_security_mode(
    auth: tuple[User, dict[str, Any]] = Depends(get_auth_context),
    x_security_token: str | None = Header(default=None, alias="X-Security-Token"),
) -> User:
    """Require role == super_admin and security=True claim via Bearer token or X-Security-Token."""
    user, payload = auth
    if user.role != UserRole.SUPER_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Admin privileges required",
        )
    if payload.get("security") is True:
        return user

    if not x_security_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Security Mode token required",
        )

    try:
        sec_payload = decode_token(x_security_token)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or expired Security Mode token",
        ) from exc

    if (
        sec_payload.get("security") is not True
        or str(sec_payload.get("sub")) != str(user.id)
        or int(sec_payload.get("token_version", -1)) != user.token_version
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Security Mode token required",
        )
    return user
