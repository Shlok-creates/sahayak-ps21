"""Append-only audit log recording helpers."""

from typing import Any
import uuid

from sqlalchemy.orm import Session

from app.models import AuditLog


def write_audit_log(
    db: Session,
    *,
    action: str,
    target: str,
    actor_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Stage an immutable audit_log row in the active SQLAlchemy session."""
    entry = AuditLog(
        actor_id=actor_id,
        action=action,
        target=target,
        details=details or {},
    )
    db.add(entry)
    return entry
