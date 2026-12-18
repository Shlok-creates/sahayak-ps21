"""Phase 2 authentication, lockout, session enforcement, PIN, and alert tests."""

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.main import app
from app.models import AuditLog, SecurityAlert, SecurityAlertType, User, UserRole
from app.security.alerts import record_alert
from app.security.hashing import hash_secret


def _unique_username(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def test_registration_success_wrong_code_and_disabled(monkeypatch, isolated_db) -> None:
    """Registration succeeds with valid code, rejects wrong code, and returns 403 when unset."""
    monkeypatch.setenv("ADMIN_REGISTRATION_CODE", "reg-secret-2026")
    get_settings.cache_clear()
    try:
        username = _unique_username("reg_ok")
        with TestClient(app) as client:
            bad_resp = client.post(
                "/auth/register",
                json={
                    "username": username,
                    "password": "StrongPassword!1",
                    "login_code": "wrong-code",
                },
            )
            assert bad_resp.status_code == 403

            ok_resp = client.post(
                "/auth/register",
                json={
                    "username": username,
                    "password": "StrongPassword!1",
                    "login_code": "reg-secret-2026",
                },
            )
            assert ok_resp.status_code == 201
            body = ok_resp.json()
            assert body["username"] == username
            assert body["role"] == "admin"

            monkeypatch.setenv("ADMIN_REGISTRATION_CODE", "")
            get_settings.cache_clear()
            disabled_resp = client.post(
                "/auth/register",
                json={
                    "username": _unique_username("reg_disabled"),
                    "password": "StrongPassword!1",
                    "login_code": "reg-secret-2026",
                },
            )
            assert disabled_resp.status_code == 403
    finally:
        get_settings.cache_clear()


def test_login_without_code_role_mismatch_super_admin_register_and_alert_cooldown(
    monkeypatch, isolated_db
) -> None:
    """Login works without login_code, enforces role selection, supports Super Admin register, and rate-limits alert emails."""
    monkeypatch.setenv("ADMIN_REGISTRATION_CODE", "reg-adm-2026")
    monkeypatch.setenv("SUPER_ADMIN_REGISTRATION_CODE", "reg-sa-2026")
    get_settings.cache_clear()

    try:
        adm_no_code = User(
            username=_unique_username("no_code_ok"),
            password_hash=hash_secret("ValidPassword!1"),
            login_code_hash=None,
            role=UserRole.ADMIN,
            institution_name="Sahayak",
        )
        isolated_db.add(adm_no_code)
        isolated_db.commit()

        sa_name = _unique_username("reg_sa_ok")
        with TestClient(app) as client:
            # 1. Login succeeds without login_code even when login_code_hash is None
            ok_login = client.post(
                "/auth/login",
                json={"username": adm_no_code.username, "password": "ValidPassword!1", "role": "admin"},
            )
            assert ok_login.status_code == 200
            assert "access_token" in ok_login.json()

            # 2. Admin attempting Super Admin sign-in fails with exact plain message
            bad_role = client.post(
                "/auth/login",
                json={"username": adm_no_code.username, "password": "ValidPassword!1", "role": "super_admin"},
            )
            assert bad_role.status_code == 403
            assert bad_role.json()["detail"] == "This account is not a Super Admin account."

            # 3. Super Admin register rejects wrong code and accepts SUPER_ADMIN_REGISTRATION_CODE
            bad_sa = client.post(
                "/auth/register",
                json={
                    "username": sa_name,
                    "password": "SuperPassword!1",
                    "login_code": "reg-adm-2026",
                    "role": "super_admin",
                },
            )
            assert bad_sa.status_code == 403

            good_sa = client.post(
                "/auth/register",
                json={
                    "username": sa_name,
                    "password": "SuperPassword!1",
                    "login_code": "reg-sa-2026",
                    "role": "super_admin",
                    "policy_accepted": True,
                },
            )
            assert good_sa.status_code == 201
            assert good_sa.json()["role"] == "super_admin"

            # Super Admin attempting Admin sign-in fails cleanly
            sa_wrong_role = client.post(
                "/auth/login",
                json={"username": sa_name, "password": "SuperPassword!1", "role": "admin"},
            )
            assert sa_wrong_role.status_code == 403
            assert sa_wrong_role.json()["detail"] == "This account is not an Admin account."

        # 4. SMTP alert formatting + 10-minute cooldown
        sent_emails: list[tuple[str, str]] = []
        monkeypatch.setattr(
            "app.security.alerts.send_plain_email",
            lambda subject, body: sent_emails.append((subject, body)) or True,
        )
        a1 = record_alert(
            isolated_db,
            SecurityAlertType.FAILED_LOGIN,
            "victim_user",
            failed_attempts=5,
            locked_until=datetime.now(timezone.utc) + timedelta(minutes=15),
            blocked_text="<script>alert(1)</script>",
            action_taken="Account locked for 15 minutes",
        )
        isolated_db.flush()
        assert a1.status == "email_sent"
        assert len(sent_emails) == 1
        subj, body = sent_emails[0]
        assert subj == "[Sahayak] Security alert: failed_login"
        assert "IST" in body
        assert "victim_user" in body
        assert "5" in body
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
        assert "Account locked for 15 minutes" in body

        # Second alert for same account + type within 10 minutes must NOT send a second email
        a2 = record_alert(
            isolated_db,
            SecurityAlertType.FAILED_LOGIN,
            "victim_user",
            failed_attempts=5,
        )
        isolated_db.flush()
        assert a2.status == "email_not_sent"
        assert len(sent_emails) == 1
    finally:
        get_settings.cache_clear()


def test_lockout_after_five_failures_and_expiration(monkeypatch, isolated_db) -> None:
    """Five wrong passwords lock the account (423 even with right password); past lock expires."""
    monkeypatch.setenv("ADMIN_REGISTRATION_CODE", "reg-secret-2026")
    get_settings.cache_clear()
    try:
        username = _unique_username("lock_test")
        with TestClient(app) as client:
            reg = client.post(
                "/auth/register",
                json={
                    "username": username,
                    "password": "CorrectPassword!1",
                    "login_code": "reg-secret-2026",
                },
            )
            assert reg.status_code == 201

            for _ in range(5):
                r = client.post(
                    "/auth/login",
                    json={
                        "username": username,
                        "password": "WrongPassword!9",
                        "login_code": "reg-secret-2026",
                    },
                )
                assert r.status_code == 401

            locked_resp = client.post(
                "/auth/login",
                json={
                    "username": username,
                    "password": "CorrectPassword!1",
                    "login_code": "reg-secret-2026",
                },
            )
            assert locked_resp.status_code == 423

        user = isolated_db.scalar(select(User).where(User.username == username))
        assert user is not None
        assert user.locked_until is not None
        user.locked_until = datetime.now(timezone.utc) - timedelta(minutes=1)
        isolated_db.commit()

        with TestClient(app) as client:
            unlocked_resp = client.post(
                "/auth/login",
                json={
                    "username": username,
                    "password": "CorrectPassword!1",
                    "login_code": "reg-secret-2026",
                },
            )
            assert unlocked_resp.status_code == 200
            assert "access_token" in unlocked_resp.json()
    finally:
        get_settings.cache_clear()


def test_successful_login_resets_failure_count(monkeypatch, isolated_db) -> None:
    """Successful login resets failed_login_count to 0."""
    monkeypatch.setenv("ADMIN_REGISTRATION_CODE", "reg-secret-2026")
    get_settings.cache_clear()
    try:
        username = _unique_username("reset_cnt")
        with TestClient(app) as client:
            assert (
                client.post(
                    "/auth/register",
                    json={
                        "username": username,
                        "password": "CorrectPassword!1",
                        "login_code": "reg-secret-2026",
                    },
                ).status_code
                == 201
            )

            for _ in range(3):
                r = client.post(
                    "/auth/login",
                    json={
                        "username": username,
                        "password": "WrongPassword!9",
                        "login_code": "reg-secret-2026",
                    },
                )
                assert r.status_code == 401

            user = isolated_db.scalar(select(User).where(User.username == username))
            assert user is not None and user.failed_login_count == 3

            ok = client.post(
                "/auth/login",
                json={
                    "username": username,
                    "password": "CorrectPassword!1",
                    "login_code": "reg-secret-2026",
                },
            )
            assert ok.status_code == 200

            isolated_db.refresh(user)
            assert user.failed_login_count == 0
    finally:
        get_settings.cache_clear()


def test_deactivation_and_token_version_mismatch(isolated_db) -> None:
    """Deactivated user's token gets 403 account_deactivated; token_version mismatch gets 401."""
    sa_name = _unique_username("sa_deact")
    admin_name = _unique_username("adm_deact")

    sa = User(
        username=sa_name,
        password_hash=hash_secret("SuperPass!1"),
        login_code_hash=hash_secret("SuperCode!1"),
        role=UserRole.SUPER_ADMIN,
        institution_name="PS21",
    )
    isolated_db.add(sa)
    isolated_db.commit()

    with TestClient(app) as client:
        sa_login = client.post(
            "/auth/login",
            json={
                "username": sa_name,
                "password": "SuperPass!1",
                "login_code": "SuperCode!1",
            },
        )
        assert sa_login.status_code == 200
        sa_token = sa_login.json()["access_token"]

        created = client.post(
            "/admin/users",
            headers={"Authorization": f"Bearer {sa_token}"},
            json={
                "username": admin_name,
                "password": "AdminPass!1",
                "login_code": "AdminCode!1",
                "role": "admin",
            },
        )
        assert created.status_code == 201
        admin_id = created.json()["id"]

        adm_login = client.post(
            "/auth/login",
            json={
                "username": admin_name,
                "password": "AdminPass!1",
                "login_code": "AdminCode!1",
            },
        )
        assert adm_login.status_code == 200
        old_admin_token = adm_login.json()["access_token"]

        deact = client.post(
            f"/admin/users/{admin_id}/deactivate",
            headers={"Authorization": f"Bearer {sa_token}"},
        )
        assert deact.status_code == 200

        me_deact = client.get(
            "/api/me",
            headers={"Authorization": f"Bearer {old_admin_token}"},
        )
        assert me_deact.status_code == 403
        assert me_deact.json() == {"error": "account_deactivated"}

        react = client.post(
            f"/admin/users/{admin_id}/activate",
            headers={"Authorization": f"Bearer {sa_token}"},
        )
        assert react.status_code == 200

        me_stale_tv = client.get(
            "/api/me",
            headers={"Authorization": f"Bearer {old_admin_token}"},
        )
        assert me_stale_tv.status_code == 401


def test_pin_verify_and_five_wrong_pins_create_alert(isolated_db) -> None:
    """Correct PIN yields security token; 5 wrong PINs lock and record a security alert."""
    sa_name = _unique_username("sa_pin")
    sa = User(
        username=sa_name,
        password_hash=hash_secret("SuperPass!1"),
        login_code_hash=hash_secret("SuperCode!1"),
        role=UserRole.SUPER_ADMIN,
        institution_name="PS21",
    )
    isolated_db.add(sa)
    isolated_db.commit()

    with TestClient(app) as client:
        sa_token = client.post(
            "/auth/login",
            json={
                "username": sa_name,
                "password": "SuperPass!1",
                "login_code": "SuperCode!1",
            },
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {sa_token}"}

        assert (
            client.post(
                "/security/pin/set",
                headers=headers,
                json={"current_password": "SuperPass!1", "pin": "491827"},
            ).status_code
            == 200
        )

        # Normal session token cannot access security endpoints
        assert client.get("/security/alerts", headers=headers).status_code == 403

        sec_resp = client.post(
            "/security/pin/verify",
            headers=headers,
            json={"pin": "491827"},
        )
        assert sec_resp.status_code == 200
        sec_token = sec_resp.json()["security_token"]

        alerts_resp = client.get(
            "/security/alerts",
            headers={"Authorization": f"Bearer {sec_token}"},
        )
        assert alerts_resp.status_code == 200

        for _ in range(5):
            bad_pin = client.post(
                "/security/pin/verify",
                headers=headers,
                json={"pin": "000000"},
            )
            assert bad_pin.status_code == 401

        assert (
            client.post(
                "/security/pin/verify",
                headers=headers,
                json={"pin": "491827"},
            ).status_code
            == 423
        )

    expected_hash = hashlib.sha256(f"pin:{sa_name}".encode("utf-8")).hexdigest()
    alert = isolated_db.scalar(
        select(SecurityAlert)
        .where(SecurityAlert.source_hash == expected_hash)
        .order_by(SecurityAlert.created_at.desc())
    )
    assert alert is not None
    assert alert.alert_type == SecurityAlertType.FAILED_LOGIN
    pin_audit = isolated_db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "account_locked")
        .order_by(AuditLog.id.desc())
    )
    assert pin_audit is not None
    assert pin_audit.details.get("reason") == "pin"


def test_alert_stores_plain_capped_id_and_sha256_never_raw_id(isolated_db) -> None:
    """record_alert stores plain-text ID capped at 64 chars (escaped only at render) + SHA-256."""
    raw_id = "<script>alert('xss')</script>_" + ("A" * 80)
    expected_hash = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()

    alert = record_alert(isolated_db, SecurityAlertType.FAILED_LOGIN, raw_id)
    isolated_db.commit()
    isolated_db.refresh(alert)

    assert alert.escaped_source_id == raw_id[:64]
    assert "&lt;" not in alert.escaped_source_id
    assert "&gt;" not in alert.escaped_source_id
    assert len(alert.escaped_source_id) == 64
    assert alert.source_hash == expected_hash
    assert alert.status == "email_not_sent"
