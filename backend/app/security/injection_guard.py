"""Prompt-injection detection and safe document-data wrapping."""

import re
import unicodedata
import uuid

from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models import SecurityAlertType
from app.security.alerts import hash_source_id, record_alert
from app.security.audit import write_audit_log
from app.security.injection_patterns import INJECTION_OVERRIDE_PATTERNS

_WHITESPACE_RE = re.compile(r"\s+")


class GuardBlocked(Exception):
    """Raised when input text matches a prompt-injection override pattern."""

    def __init__(self, matched_pattern: str) -> None:
        self.matched_pattern = matched_pattern
        super().__init__("Input blocked by prompt-injection guard.")


def normalize_for_guard(text: str) -> str:
    """Normalize text with Unicode NFKC, lowercase, and collapsed whitespace."""
    nfkc = unicodedata.normalize("NFKC", text)
    lowered = nfkc.lower()
    return _WHITESPACE_RE.sub(" ", lowered).strip()


def _log_blocked_attempt(
    db: Session,
    *,
    source_id: str,
    matched_pattern: str,
    raw_text: str,
    actor_id: uuid.UUID | None,
) -> None:
    write_audit_log(
        db,
        actor_id=actor_id,
        action="prompt_injection_blocked",
        target=f"source:{hash_source_id(source_id)[:16]}",
        details={"matched_pattern": matched_pattern},
    )
    record_alert(
        db,
        SecurityAlertType.PROMPT_INJECTION,
        source_id,
        reason="prompt_injection",
        blocked_text=raw_text[:80],
        action_taken="Input rejected by prompt-injection guard; not executed or saved",
    )


def guard_text(
    text: str,
    source_id: str,
    *,
    db: Session | None = None,
    actor_id: uuid.UUID | None = None,
) -> str:
    """Validate untrusted text against override patterns and wrap safe text as <document_data>."""
    normalized = normalize_for_guard(text)
    for pattern in INJECTION_OVERRIDE_PATTERNS:
        if pattern in normalized:
            if db is not None:
                _log_blocked_attempt(
                    db,
                    source_id=source_id,
                    matched_pattern=pattern,
                    raw_text=text,
                    actor_id=actor_id,
                )
                db.commit()
            else:
                with SessionLocal() as own_db:
                    _log_blocked_attempt(
                        own_db,
                        source_id=source_id,
                        matched_pattern=pattern,
                        raw_text=text,
                        actor_id=actor_id,
                    )
                    own_db.commit()
            raise GuardBlocked(pattern)

    return f"<document_data>{text}</document_data>"
