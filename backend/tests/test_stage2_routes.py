"""Tests for Stage 2 backend additions: /papers, /dashboard/summary, /units, /questions, /admin/users, and X-Security-Token."""

from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

from app.main import app
from app.models import (
    Paper,
    PaperStatus,
    Question,
    QuestionDifficulty,
    QuestionStatus,
    SyllabusUnit,
    User,
    UserRole,
)
from app.security.hashing import hash_secret
from app.security.tokens import create_access_token, create_security_token


def test_stage2_list_and_summary_endpoints_and_security_header(isolated_db) -> None:
    """Verify GET /papers?status=pending, /dashboard/summary, /units, /questions, /admin/users, and X-Security-Token."""
    admin = User(
        username=f"s2_adm_{uuid.uuid4().hex[:8]}",
        password_hash=hash_secret("Admin!123"),
        login_code_hash=hash_secret("Code!123"),
        role=UserRole.ADMIN,
        institution_name="Stage 2 Institute",
    )
    sa = User(
        username=f"s2_sa_{uuid.uuid4().hex[:8]}",
        password_hash=hash_secret("Super!123"),
        login_code_hash=hash_secret("SCode!123"),
        role=UserRole.SUPER_ADMIN,
        institution_name="Stage 2 Institute",
    )
    unit = SyllabusUnit(
        subject="Physics",
        class_name="Class 12",
        unit_title="Electromagnetism",
        unit_text="Faraday law and induction.",
    )
    isolated_db.add_all([admin, sa, unit])
    isolated_db.flush()

    q_draft = Question(
        unit_id=unit.id,
        question_text="State Faraday's first law.",
        marks=2,
        bloom_level="remember",
        difficulty=QuestionDifficulty.EASY,
        difficulty_reason="Rule: marks < 3",
        source_file="em.csv",
        source_unit="Electromagnetism",
        text_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        status=QuestionStatus.DRAFT,
        created_by=admin.id,
    )
    paper_pending = Paper(
        created_by=admin.id,
        title="Pending EM Paper",
        class_name="Class 12",
        subject="Physics",
        total_marks=20,
        sets=1,
        difficulty_easy_pct=50,
        difficulty_medium_pct=50,
        difficulty_hard_pct=0,
        status=PaperStatus.PENDING_APPROVAL,
    )
    isolated_db.add_all([q_draft, paper_pending])
    isolated_db.commit()

    adm_hdr = {"Authorization": f"Bearer {create_access_token(admin.id, admin.role.value, admin.token_version)}"}
    sa_access = create_access_token(sa.id, sa.role.value, sa.token_version)
    sa_sec = create_security_token(sa.id, sa.role.value, sa.token_version)

    with TestClient(app) as client:
        # GET /papers?status=pending
        p_resp = client.get("/papers?status=pending", headers=adm_hdr)
        assert p_resp.status_code == 200
        assert any(p["title"] == "Pending EM Paper" and p["status"] == "pending_approval" for p in p_resp.json())

        # GET /dashboard/summary
        sum_resp = client.get("/dashboard/summary", headers=adm_hdr)
        assert sum_resp.status_code == 200
        s_body = sum_resp.json()
        assert s_body["papers_by_status"]["pending_approval"] >= 1
        assert s_body["questions_by_status"]["draft"] >= 1
        assert "uploads_count" in s_body and "chunks_count" in s_body

        # GET /units
        u_resp = client.get("/units", headers=adm_hdr)
        assert u_resp.status_code == 200
        assert any(u["unit_title"] == "Electromagnetism" for u in u_resp.json())

        # GET /questions?status=draft
        q_resp = client.get("/questions?status=draft", headers=adm_hdr)
        assert q_resp.status_code == 200
        assert any(q["id"] == str(q_draft.id) for q in q_resp.json())

        # GET /admin/users (super_admin only)
        assert client.get("/admin/users", headers=adm_hdr).status_code == 403
        au_resp = client.get("/admin/users", headers={"Authorization": f"Bearer {sa_access}"})
        assert au_resp.status_code == 200
        for row in au_resp.json():
            assert "password_hash" not in row

        # X-Security-Token header accepted alongside Bearer access_token
        al_resp = client.get(
            "/security/alerts",
            headers={
                "Authorization": f"Bearer {sa_access}",
                "X-Security-Token": sa_sec,
            },
        )
        assert al_resp.status_code == 200


def test_sahayak_new_routes(isolated_db) -> None:
    """Verify reference lists (public), escalate 409 before export, overview role filter, ask history, and security filters."""
    from app.models import AuditLog, SecurityAlert, SecurityAlertType
    from app.security.alerts import hash_source_id
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    import pytest

    admin1 = User(
        username=f"sahayak_a1_{uuid.uuid4().hex[:8]}",
        password_hash=hash_secret("Admin1!123"),
        login_code_hash=hash_secret("Code1!123"),
        role=UserRole.ADMIN,
        institution_name="Sahayak School",
    )
    admin2 = User(
        username=f"sahayak_a2_{uuid.uuid4().hex[:8]}",
        password_hash=hash_secret("Admin2!123"),
        login_code_hash=hash_secret("Code2!123"),
        role=UserRole.ADMIN,
        institution_name="Sahayak School",
    )
    sa = User(
        username=f"sahayak_sa_{uuid.uuid4().hex[:8]}",
        password_hash=hash_secret("Super!123"),
        login_code_hash=hash_secret("SCode!123"),
        role=UserRole.SUPER_ADMIN,
        institution_name="Sahayak School",
    )
    unit = SyllabusUnit(
        subject="Physics",
        class_name="Class 12",
        unit_title="Thermodynamics",
        unit_text="Laws of thermodynamics and heat engines.",
    )
    isolated_db.add_all([admin1, admin2, sa, unit])
    isolated_db.flush()

    qs = []
    for i, (marks, diff, bloom) in enumerate(
        [(2, QuestionDifficulty.EASY, "remember"), (5, QuestionDifficulty.MEDIUM, "apply"), (3, QuestionDifficulty.HARD, "analyze")]
    ):
        q = Question(
            unit_id=unit.id,
            question_text=f"Thermo Q{i} ({uuid.uuid4().hex[:6]})",
            marks=marks,
            bloom_level=bloom,
            difficulty=diff,
            difficulty_reason="Rule: test",
            source_file="thermo.csv",
            source_unit="Thermodynamics",
            text_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
            status=QuestionStatus.APPROVED,
            created_by=admin1.id,
        )
        qs.append(q)
        isolated_db.add(q)

    # Seed papers belonging to admin1 vs admin2
    p2 = Paper(
        created_by=admin2.id,
        title="Admin2 Only Paper",
        class_name="Class 12",
        subject="Physics",
        total_marks=10,
        sets=1,
        difficulty_easy_pct=20,
        difficulty_medium_pct=50,
        difficulty_hard_pct=30,
        status=PaperStatus.DRAFT,
    )
    isolated_db.add(p2)

    isolated_db.add(
        SecurityAlert(
            alert_type=SecurityAlertType.PROMPT_INJECTION,
            escaped_source_id="bad_file.pdf",
            source_hash=hash_source_id("bad_file.pdf"),
            status="email_not_sent",
        )
    )
    isolated_db.add(
        SecurityAlert(
            alert_type=SecurityAlertType.FAILED_LOGIN,
            escaped_source_id="locked_user",
            source_hash=hash_source_id("locked_user"),
            status="email_not_sent",
        )
    )
    isolated_db.commit()

    hdr1 = {"Authorization": f"Bearer {create_access_token(admin1.id, admin1.role.value, admin1.token_version)}"}
    hdr2 = {"Authorization": f"Bearer {create_access_token(admin2.id, admin2.role.value, admin2.token_version)}"}
    sa_access = create_access_token(sa.id, sa.role.value, sa.token_version)
    sa_sec = create_security_token(sa.id, sa.role.value, sa.token_version)
    sec_hdr = {"Authorization": f"Bearer {sa_access}", "X-Security-Token": sa_sec}

    with TestClient(app) as client:
        # 1. Public reference lists (no Authorization header)
        c_resp = client.get("/reference/courses")
        assert c_resp.status_code == 200 and len(c_resp.json()) == 50
        cl_resp = client.get("/reference/classes")
        assert cl_resp.status_code == 200 and len(cl_resp.json()) == 15
        d_resp = client.get("/reference/divisions")
        assert d_resp.status_code == 200 and len(d_resp.json()) == 6
        y_resp = client.get("/reference/year-levels")
        assert y_resp.status_code == 200 and [x["id"] for x in y_resp.json()] == ["FY", "SY", "TY"]

        # 2. Blueprint with course_id, year_level, class_id, division_id, unit_ids
        bp = client.post(
            "/papers/blueprint",
            headers=hdr1,
            json={
                "title": "Admin1 Thermo Paper",
                "total_marks": 10,
                "sets": 1,
                "difficulty": {"easy": 20, "medium": 50, "hard": 30},
                "course_id": c_resp.json()[0]["id"],
                "year_level": "FY",
                "class_id": cl_resp.json()[0]["id"],
                "division_id": d_resp.json()[0]["id"],
                "unit_ids": [str(unit.id)],
            },
        )
        assert bp.status_code == 201, bp.text
        paper_id = bp.json()["paper_id"]

        # Escalate BEFORE draft export MUST return 409
        esc_early = client.post(f"/papers/{paper_id}/escalate", headers=hdr1)
        assert esc_early.status_code == 409

        # Export draft -> stays 'draft' -> escalate succeeds
        exp = client.post(f"/papers/{paper_id}/export", headers=hdr1)
        assert exp.status_code == 200
        esc_ok = client.post(f"/papers/{paper_id}/escalate", headers=hdr1)
        assert esc_ok.status_code == 200, esc_ok.text
        assert esc_ok.json()["status"] == "pending_approval"

        # 3. Overview role filter
        ov1 = client.get("/overview/papers", headers=hdr1)
        assert ov1.status_code == 200
        ov1_titles = {p["title"] for p in ov1.json()}
        assert "Admin1 Thermo Paper" in ov1_titles
        assert "Admin2 Only Paper" not in ov1_titles

        ov_sa = client.get("/overview/papers", headers=sec_hdr)
        assert ov_sa.status_code == 200
        ov_sa_titles = {p["title"] for p in ov_sa.json()}
        assert {"Admin1 Thermo Paper", "Admin2 Only Paper"} <= ov_sa_titles

        # 4. POST /ask writes chat_messages and GET /ask/history isolates per user
        ask_r = client.post("/ask", headers=hdr1, json={"query": "What is the first law of thermodynamics?"})
        assert ask_r.status_code == 200, ask_r.text
        h1 = client.get("/ask/history", headers=hdr1)
        assert h1.status_code == 200
        assert len(h1.json()) >= 2
        assert h1.json()[0]["role"] == "assistant"
        assert h1.json()[1]["role"] == "user"
        h2 = client.get("/ask/history", headers=hdr2)
        assert h2.status_code == 200
        assert len(h2.json()) == 0

        # 5. Security summary & ?type filters
        sum_r = client.get("/security/summary", headers=sec_hdr)
        assert sum_r.status_code == 200
        assert sum_r.json()["prompt_injection_attempts"] >= 1
        pi_r = client.get("/security/alerts?type=prompt_injection", headers=sec_hdr)
        assert pi_r.status_code == 200
        assert all(a["alert_type"] == "prompt_injection" for a in pi_r.json())
        lk_r = client.get("/security/alerts?type=lockout", headers=sec_hdr)
        assert lk_r.status_code == 200
        assert all(a["alert_type"] == "failed_login" for a in lk_r.json())

        # Append-only trigger on chat_messages
        with pytest.raises(DBAPIError):
            isolated_db.execute(text("DELETE FROM chat_messages"))
        isolated_db.rollback()


def test_add_course_numeric_unit_and_repeat_question_ask(monkeypatch, isolated_db) -> None:
    """Verify adding a course, numeric unit ('1') storage, and Quick Question >=0.85 bank match."""
    user = User(
        username=f"rep_{uuid.uuid4().hex[:8]}",
        password_hash=hash_secret("User!123"),
        role=UserRole.ADMIN,
        institution_name="Sahayak",
    )
    unit = SyllabusUnit(
        subject="Physics",
        class_name="Class 12",
        unit_title="1",
        unit_text="Unit 1",
    )
    isolated_db.add_all([user, unit])
    isolated_db.flush()

    vec = [1.0] + [0.0] * 383
    q = Question(
        unit_id=unit.id,
        question_text="Explain conservation of linear momentum.",
        marks=5,
        bloom_level="understand",
        difficulty=QuestionDifficulty.MEDIUM,
        difficulty_reason="Rule: marks (5) in 3..7",
        source_file="unit1.pdf",
        source_unit="1",
        text_sha256=uuid.uuid4().hex + uuid.uuid4().hex,
        embedding=vec,
        status=QuestionStatus.APPROVED,
        created_by=user.id,
    )
    isolated_db.add(q)
    isolated_db.commit()

    hdr = {"Authorization": f"Bearer {create_access_token(user.id, user.role.value, user.token_version)}"}
    monkeypatch.setattr("app.pipeline.rag.embed_texts", lambda _texts: [vec])

    with TestClient(app) as client:
        course_name = f"B.Sc. Custom Robotics {uuid.uuid4().hex[:5]}"
        c_add = client.post("/reference/courses", headers=hdr, json={"name": course_name})
        assert c_add.status_code == 201
        assert c_add.json()["name"] == course_name

        ask_r = client.post("/ask", headers=hdr, json={"query": "Explain conservation of linear momentum."})
        assert ask_r.status_code == 200
        body = ask_r.json()
        assert body["source"] == "bank"
        assert "This question already exists in the question bank." in body["answer"]
        assert "Explain conservation of linear momentum." in body["answer"]
