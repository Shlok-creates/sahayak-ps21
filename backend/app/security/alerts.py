"""Security alert recording, 10-minute cooldown, and optional SMTP notification engine."""

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import hashlib
import html
import logging
import re
import smtplib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import SecurityAlert, SecurityAlertType

logger = logging.getLogger(__name__)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_IST = timezone(timedelta(hours=5, minutes=30))
ALERT_EMAIL_COOLDOWN_MINUTES = 10


def hash_source_id(raw_id: str) -> str:
    """Compute SHA-256 hex digest of a raw source identifier."""
    return hashlib.sha256(raw_id.encode("utf-8")).hexdigest()


def sanitize_source_id(raw_id: str) -> str:
    """Strip control characters and cap source identifier at 64 plain-text chars.

    HTML escaping is intentionally performed only at UI render time.
    """
    no_ctrl = _CONTROL_CHAR_RE.sub(" ", raw_id)
    return no_ctrl[:64]


def _format_ist(dt: datetime | None) -> str:
    if dt is None:
        return "Not locked"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_IST).strftime("%Y-%m-%d %H:%M:%S IST")


def send_plain_email(subject: str, body: str) -> bool:
    """Send a notification email to ALERT_EMAIL_TO using configured SMTP settings; never raise."""
    settings = get_settings()
    if not settings.smtp_host.strip() or not settings.alert_email_to.strip():
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_user.strip() or "noreply@sahayak.local"
    msg["To"] = settings.alert_email_to.strip()
    msg.set_content(body)

    try:
        with smtplib.SMTP(settings.smtp_host.strip(), settings.smtp_port, timeout=5) as server:
            server.ehlo()
            try:
                server.starttls()
                server.ehlo()
            except smtplib.SMTPException:
                pass
            if settings.smtp_user.strip() and settings.smtp_password:
                server.login(settings.smtp_user.strip(), settings.smtp_password)
            server.send_message(msg)
        return True
    except Exception as exc:
        logger.warning("Failed to send notification email: %s", exc)
        return False


def _recent_email_sent(db: Session, alert_type: SecurityAlertType, source_hash: str) -> bool:
    """Enforce at most one email per alert type per account every 10 minutes."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=ALERT_EMAIL_COOLDOWN_MINUTES)
    existing = db.scalar(
        select(SecurityAlert.id)
        .where(
            SecurityAlert.alert_type == alert_type,
            SecurityAlert.source_hash == source_hash,
            SecurityAlert.status == "email_sent",
            SecurityAlert.created_at >= cutoff,
        )
        .limit(1)
    )
    return existing is not None


def _try_send_alert_email(
    alert_type: SecurityAlertType,
    escaped_id: str,
    *,
    failed_attempts: int | None = None,
    locked_until: datetime | None = None,
    blocked_text: str | None = None,
    action_taken: str | None = None,
) -> bool:
    """Attempt SMTP notification to the Super Admin; never raise on failure."""
    now_ist = _format_ist(datetime.now(timezone.utc))
    escaped_blocked = html.escape(_CONTROL_CHAR_RE.sub(" ", blocked_text or ""))[:80] or "N/A"
    body_lines = [
        f"Alert type: {alert_type.value}",
        f"Time (IST): {now_ist}",
        f"Account / source attempted: {html.escape(escaped_id)}",
        f"Failed attempts: {failed_attempts if failed_attempts is not None else 'N/A'}",
        f"Locked until: {_format_ist(locked_until)}",
        f"Blocked content (escaped, shortened, never executed): {escaped_blocked}",
        f"Action taken: {action_taken or 'Alert logged'}",
    ]
    return send_plain_email(
        subject=f"[Sahayak] Security alert: {alert_type.value}",
        body="\n".join(body_lines),
    )


def record_alert(
    db: Session,
    alert_type: SecurityAlertType,
    raw_id: str,
    *,
    reason: str | None = None,
    failed_attempts: int | None = None,
    locked_until: datetime | None = None,
    blocked_text: str | None = None,
    action_taken: str | None = None,
) -> SecurityAlert:
    """Persist a security_alerts row and send at most one alert email per account per 10 minutes."""
    escaped_id = sanitize_source_id(raw_id)
    source_hash = hash_source_id(raw_id)

    if _recent_email_sent(db, alert_type, source_hash):
        email_sent = False
    else:
        email_sent = _try_send_alert_email(
            alert_type,
            escaped_id,
            failed_attempts=failed_attempts,
            locked_until=locked_until,
            blocked_text=blocked_text,
            action_taken=action_taken or reason,
        )
    status = "email_sent" if email_sent else "email_not_sent"

    alert = SecurityAlert(
        alert_type=alert_type,
        escaped_source_id=escaped_id,
        source_hash=source_hash,
        status=status,
    )
    db.add(alert)
    return alert
