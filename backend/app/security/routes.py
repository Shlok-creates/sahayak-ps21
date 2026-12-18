"""Authentication, user management, and Security Mode API routes."""

from datetime import datetime, timedelta, timezone
import csv
import io
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import (
    AuditLog,
    ExportedPaperHash,
    PolicyAcceptance,
    PromptHashLog,
    RiskRegister,
    SecurityAlert,
    SecurityAlertType,
    User,
    UserRole,
)
from app.security.alerts import record_alert
from app.security.audit import write_audit_log
from app.security.controls import CONTROL_MATRIX
from app.security.deps import (
    AccountDeactivatedError,
    get_current_user,
    require_security_mode,
    require_super_admin,
)
from app.security.hashing import constant_time_equals, hash_secret, verify_secret
from app.security.tokens import create_access_token, create_security_token

LOCKOUT_MAX_FAILURES = 5
LOCKOUT_MINUTES = 15

auth_router = APIRouter(prefix="/auth", tags=["auth"])
api_router = APIRouter(prefix="/api", tags=["api"])
admin_router = APIRouter(prefix="/admin/users", tags=["admin"])
security_router = APIRouter(prefix="/security", tags=["security"])


class RegisterRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1)
    login_code: str = Field(min_length=1)
    role: UserRole = Field(default=UserRole.ADMIN)
    policy_accepted: bool = Field(default=True)
    institution_name: str = Field(default="Sahayak Institution", min_length=1)
    full_name: str | None = None
    country: str | None = None
    organization_website: str | None = None


class LoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)
    login_code: str | None = Field(default=None)
    role: UserRole | None = Field(default=None)


class AdminCreateUserRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1)
    login_code: str = Field(min_length=1)
    role: UserRole
    institution_name: str = Field(default="PS21 Institution", min_length=1)


class SetPinRequest(BaseModel):
    current_password: str = Field(min_length=1)
    pin: str = Field(min_length=4, max_length=64)


class VerifyPinRequest(BaseModel):
    pin: str = Field(min_length=1)


def _user_summary(user: User) -> dict:
    return {
        "id": str(user.id),
        "username": user.username,
        "role": user.role.value,
        "is_active": user.is_active,
        "institution_name": user.institution_name,
        "full_name": user.full_name,
        "locked_until": user.locked_until.isoformat() if user.locked_until else None,
        "failed_login_count": user.failed_login_count,
    }


def _apply_failed_attempt(
    db: Session,
    user: User,
    *,
    fail_action: str,
    raw_alert_id: str,
    reason: str | None = None,
) -> None:
    """Increment failure count and lock for 15 minutes at 5 consecutive failures."""
    user.failed_login_count += 1
    details = {"reason": reason} if reason else {}
    write_audit_log(
        db,
        actor_id=user.id,
        action=fail_action,
        target=f"user:{user.id}",
        details=details,
    )
    if user.failed_login_count >= LOCKOUT_MAX_FAILURES:
        user.locked_until = datetime.now(timezone.utc) + timedelta(minutes=LOCKOUT_MINUTES)
        user.failed_login_count = 0
        write_audit_log(
            db,
            actor_id=user.id,
            action="account_locked",
            target=f"user:{user.id}",
            details=details,
        )
        record_alert(
            db,
            SecurityAlertType.FAILED_LOGIN,
            raw_alert_id,
            reason=reason,
            failed_attempts=LOCKOUT_MAX_FAILURES,
            locked_until=user.locked_until,
            blocked_text=f"Repeated failed {reason or 'login'} attempts for {raw_alert_id}",
            action_taken=f"Account locked for {LOCKOUT_MINUTES} minutes",
        )
    db.commit()


@auth_router.post("/register", status_code=status.HTTP_201_CREATED)
def register_admin(payload: RegisterRequest, db: Session = Depends(get_db)):
    """Register an Admin or Super Admin user using the configured role registration code."""
    settings = get_settings()
    if payload.role == UserRole.SUPER_ADMIN:
        configured_code = settings.super_admin_registration_code
    else:
        configured_code = settings.admin_registration_code

    if not configured_code:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{payload.role.value.replace('_', ' ').title()} registration is disabled",
        )

    if not constant_time_equals(payload.login_code, configured_code):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid registration code",
        )

    existing = db.scalar(select(User).where(User.username == payload.username))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already exists",
        )

    user = User(
        username=payload.username,
        password_hash=hash_secret(payload.password),
        login_code_hash=hash_secret(payload.login_code),
        role=payload.role,
        is_active=True,
        failed_login_count=0,
        token_version=0,
        institution_name=payload.institution_name,
        full_name=payload.full_name.strip() if payload.full_name else None,
        country=payload.country.strip() if payload.country else None,
        organization_website=payload.organization_website.strip() if payload.organization_website else None,
    )
    db.add(user)
    db.flush()

    if payload.policy_accepted:
        db.add(PolicyAcceptance(user_id=user.id, policy_version="sahayak-policy-v1"))

    write_audit_log(
        db,
        actor_id=user.id,
        action="admin_registered" if payload.role == UserRole.ADMIN else "super_admin_registered",
        target=f"user:{user.id}",
        details={"role": user.role.value},
    )
    db.commit()
    db.refresh(user)
    return _user_summary(user)


@auth_router.post("/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    """Authenticate a user with username + password (+ optional role check) and issue an 8-hour JWT."""
    user = db.scalar(select(User).where(User.username == payload.username))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    if not user.is_active:
        raise AccountDeactivatedError()

    now = datetime.now(timezone.utc)
    if user.locked_until is not None and user.locked_until > now:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Account is temporarily locked. Try again later.",
        )

    password_ok = verify_secret(user.password_hash, payload.password)
    if not password_ok:
        _apply_failed_attempt(
            db,
            user,
            fail_action="login_failed",
            raw_alert_id=user.username,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    if payload.role is not None and user.role != payload.role:
        msg = (
            "This account is not a Super Admin account."
            if payload.role == UserRole.SUPER_ADMIN
            else "This account is not an Admin account."
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)

    user.failed_login_count = 0
    user.locked_until = None
    token = create_access_token(user.id, user.role.value, user.token_version)
    write_audit_log(
        db,
        actor_id=user.id,
        action="login_success",
        target=f"user:{user.id}",
    )
    db.commit()
    return {"access_token": token, "token_type": "bearer"}


@auth_router.post("/logout")
def logout(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Record user logout in audit_log."""
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="logout",
        target=f"user:{current_user.id}",
    )
    db.commit()
    return {"status": "ok"}


@api_router.get("/me")
def read_me(current_user: User = Depends(get_current_user)):
    """Return current user profile for UI status polling."""
    return _user_summary(current_user)


@admin_router.get("")
def admin_list_users(
    _current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Super Admin route to list user summaries (no hashes or secrets)."""
    users = db.scalars(select(User).order_by(User.created_at.desc())).all()
    return [_user_summary(u) for u in users]


@admin_router.post("", status_code=status.HTTP_201_CREATED)
def admin_create_user(
    payload: AdminCreateUserRequest,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Super Admin route to create an admin or super_admin user."""
    existing = db.scalar(select(User).where(User.username == payload.username))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already exists",
        )

    user = User(
        username=payload.username,
        password_hash=hash_secret(payload.password),
        login_code_hash=hash_secret(payload.login_code),
        role=payload.role,
        is_active=True,
        failed_login_count=0,
        token_version=0,
        institution_name=payload.institution_name,
    )
    db.add(user)
    db.flush()

    write_audit_log(
        db,
        actor_id=current_user.id,
        action="user_created",
        target=f"user:{user.id}",
        details={"role": user.role.value},
    )
    db.commit()
    db.refresh(user)
    return _user_summary(user)


def _get_target_user_or_404(db: Session, user_id: uuid.UUID) -> User:
    target_user = db.get(User, user_id)
    if target_user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return target_user


@admin_router.post("/{user_id}/deactivate")
def deactivate_user(
    user_id: uuid.UUID,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Deactivate a user and increment token_version to invalidate existing tokens."""
    target_user = _get_target_user_or_404(db, user_id)
    target_user.is_active = False
    target_user.token_version += 1
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="user_deactivated",
        target=f"user:{target_user.id}",
    )
    db.commit()
    return {
        "id": str(target_user.id),
        "is_active": target_user.is_active,
        "token_version": target_user.token_version,
    }


@admin_router.post("/{user_id}/activate")
def activate_user(
    user_id: uuid.UUID,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Reactivate a deactivated user."""
    target_user = _get_target_user_or_404(db, user_id)
    target_user.is_active = True
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="user_activated",
        target=f"user:{target_user.id}",
    )
    db.commit()
    return {"id": str(target_user.id), "is_active": target_user.is_active}


@admin_router.post("/{user_id}/unlock")
def unlock_user(
    user_id: uuid.UUID,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Clear lockout and reset failed_login_count for a user."""
    target_user = _get_target_user_or_404(db, user_id)
    target_user.locked_until = None
    target_user.failed_login_count = 0
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="user_unlocked",
        target=f"user:{target_user.id}",
    )
    db.commit()
    return {"id": str(target_user.id), "unlocked": True}


@security_router.post("/mode/enter")
def enter_security_mode(
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Enter Super Admin Security Mode directly without requiring a PIN prompt."""
    sec_token = create_security_token(
        current_user.id,
        current_user.role.value,
        current_user.token_version,
    )
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="security_mode_entered",
        target=f"user:{current_user.id}",
    )
    db.commit()
    return {"security_token": sec_token, "token_type": "bearer"}


@security_router.post("/pin/set")
def set_security_pin(
    payload: SetPinRequest,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Set the Super Admin's Security Mode PIN after verifying current password."""
    if not verify_secret(current_user.password_hash, payload.current_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid current password",
        )

    current_user.pin_hash = hash_secret(payload.pin)
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="security_pin_set",
        target=f"user:{current_user.id}",
    )
    db.commit()
    return {"status": "ok"}


@security_router.post("/pin/verify")
def verify_security_pin(
    payload: VerifyPinRequest,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Verify Security Mode PIN and return a 10-minute security=true JWT."""
    now = datetime.now(timezone.utc)
    if current_user.locked_until is not None and current_user.locked_until > now:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Account is temporarily locked. Try again later.",
        )

    if not current_user.pin_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Security PIN has not been set",
        )

    if not verify_secret(current_user.pin_hash, payload.pin):
        _apply_failed_attempt(
            db,
            current_user,
            fail_action="security_pin_failed",
            raw_alert_id=f"pin:{current_user.username}",
            reason="pin",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid PIN",
        )

    current_user.failed_login_count = 0
    current_user.locked_until = None
    sec_token = create_security_token(
        current_user.id,
        current_user.role.value,
        current_user.token_version,
    )
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="security_mode_entered",
        target=f"user:{current_user.id}",
    )
    db.commit()
    return {"security_token": sec_token, "token_type": "bearer"}


@security_router.get("/summary")
def security_summary(
    _current_user: User = Depends(require_security_mode),
    db: Session = Depends(get_db),
):
    """Return live counts for each Security Mode shortcut card."""
    now = datetime.now(timezone.utc)
    prompt_injection_attempts = int(
        db.scalar(
            select(func.count(SecurityAlert.id)).where(
                SecurityAlert.alert_type == SecurityAlertType.PROMPT_INJECTION
            )
        )
        or 0
    )
    failed_login_alerts = int(
        db.scalar(
            select(func.count(SecurityAlert.id)).where(
                SecurityAlert.alert_type == SecurityAlertType.FAILED_LOGIN
            )
        )
        or 0
    )
    locked_accounts = int(
        db.scalar(
            select(func.count(User.id)).where(
                User.locked_until.is_not(None),
                User.locked_until > now,
            )
        )
        or 0
    )
    audit_log_count = int(db.scalar(select(func.count(AuditLog.id))) or 0)
    security_alerts_count = int(db.scalar(select(func.count(SecurityAlert.id))) or 0)
    verified_papers_count = int(db.scalar(select(func.count(ExportedPaperHash.id))) or 0)
    risk_count = int(db.scalar(select(func.count(RiskRegister.id))) or 0)

    return {
        "prompt_injection_attempts": prompt_injection_attempts,
        "locked_accounts": locked_accounts,
        "failed_login_alerts": failed_login_alerts,
        "audit_log_count": audit_log_count,
        "security_alerts_count": security_alerts_count,
        "verified_papers_count": verified_papers_count,
        "evidence_controls_count": len(CONTROL_MATRIX) + risk_count,
    }


@security_router.get("/alerts")
def list_security_alerts(
    alert_type_filter: str | None = Query(default=None, alias="type"),
    _current_user: User = Depends(require_security_mode),
    db: Session = Depends(get_db),
):
    """List recent security alerts for Security Mode, with optional ?type=prompt_injection|lockout filter."""
    stmt = select(SecurityAlert).order_by(SecurityAlert.created_at.desc())
    if alert_type_filter is not None and alert_type_filter.strip():
        norm = alert_type_filter.strip().lower()
        mapping = {
            "prompt_injection": SecurityAlertType.PROMPT_INJECTION,
            "lockout": SecurityAlertType.FAILED_LOGIN,
            "failed_login": SecurityAlertType.FAILED_LOGIN,
            "tamper_suspected": SecurityAlertType.TAMPER_SUSPECTED,
        }
        if norm not in mapping:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid alert type filter: {alert_type_filter}",
            )
        stmt = stmt.where(SecurityAlert.alert_type == mapping[norm])

    alerts = db.scalars(stmt.limit(100)).all()
    return [
        {
            "id": str(alert.id),
            "alert_type": alert.alert_type.value,
            "escaped_source_id": alert.escaped_source_id,
            "source_hash": alert.source_hash,
            "status": alert.status,
            "created_at": alert.created_at.isoformat(),
        }
        for alert in alerts
    ]


@security_router.get("/audit-log")
def list_audit_log(
    _current_user: User = Depends(require_security_mode),
    db: Session = Depends(get_db),
):
    """List recent immutable audit_log rows (Security Mode required)."""
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(100)).all()
    return [
        {
            "id": row.id,
            "actor_id": str(row.actor_id) if row.actor_id else None,
            "action": row.action,
            "target": row.target,
            "details": row.details,
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]


@security_router.get("/evidence.csv")
def export_security_evidence_csv(
    current_user: User = Depends(require_security_mode),
    db: Session = Depends(get_db),
):
    """Export GRC evidence CSV (audit_log, prompt_hash_log, controls, risk_register + 5x5 heatmap)."""
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="evidence_exported",
        target="security:evidence.csv",
    )
    db.commit()

    audit_rows = db.scalars(select(AuditLog).order_by(AuditLog.id.asc())).all()
    prompt_rows = db.scalars(select(PromptHashLog).order_by(PromptHashLog.created_at.asc())).all()
    risk_rows = db.scalars(select(RiskRegister).order_by(RiskRegister.created_at.asc())).all()

    buf = io.StringIO()
    writer = csv.writer(buf)

    # Section 1: audit_log
    writer.writerow(["SECTION 1: AUDIT_LOG"])
    writer.writerow(["id", "actor_id", "action", "target", "details", "created_at"])
    for r in audit_rows:
        writer.writerow([
            r.id,
            str(r.actor_id) if r.actor_id else "",
            r.action,
            r.target,
            json.dumps(r.details, sort_keys=True),
            r.created_at.isoformat(),
        ])
    writer.writerow([])

    # Section 2: prompt_hash_log (hashes only, no prompt text)
    writer.writerow(["SECTION 2: PROMPT_HASH_LOG"])
    writer.writerow(["id", "model_name", "prompt_sha256", "created_at"])
    for p in prompt_rows:
        writer.writerow([str(p.id), p.model_name, p.prompt_sha256, p.created_at.isoformat()])
    writer.writerow([])

    # Section 3: Control mapping matrix (ISO 27001 & OWASP)
    writer.writerow(["SECTION 3: CONTROL_MAPPING_MATRIX"])
    writer.writerow(["framework", "control_id", "title", "implementation", "status"])
    for ctrl in CONTROL_MATRIX:
        writer.writerow([
            ctrl["framework"],
            ctrl["control_id"],
            ctrl["title"],
            ctrl["implementation"],
            ctrl["status"],
        ])
    writer.writerow([])

    # Section 4: risk_register + 5x5 heat map summary
    writer.writerow(["SECTION 4: RISK_REGISTER"])
    writer.writerow(["id", "title", "likelihood", "impact", "owner", "status", "created_at"])
    heatmap: dict[tuple[int, int], int] = {
        (l, imp): 0 for l in range(1, 6) for imp in range(1, 6)
    }
    for rk in risk_rows:
        writer.writerow([
            str(rk.id),
            rk.title,
            rk.likelihood,
            rk.impact,
            rk.owner,
            rk.status,
            rk.created_at.isoformat(),
        ])
        if 1 <= rk.likelihood <= 5 and 1 <= rk.impact <= 5:
            heatmap[(rk.likelihood, rk.impact)] += 1

    writer.writerow([])
    writer.writerow(["RISK_HEAT_MAP_5X5 (rows=likelihood 1..5, cols=impact 1..5)"])
    writer.writerow(["likelihood\\impact", "1", "2", "3", "4", "5"])
    for l in range(1, 6):
        writer.writerow([str(l)] + [heatmap[(l, imp)] for imp in range(1, 6)])

    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="ps21_evidence.csv"'},
    )
