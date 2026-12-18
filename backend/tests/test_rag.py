"""Phase 3 tests for multilingual NLP, harness, PDR, Map-Reduce, and /ask RAG."""

import json
from pathlib import Path
import re
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
import httpx
from langdetect import LangDetectException
from pydantic import BaseModel
from sqlalchemy import select

from app.config import get_settings
from app.main import app
from app.models import (
    AskLog,
    Chunk,
    ParentSection,
    PromptHashLog,
    Question,
    QuestionDifficulty,
    QuestionStatus,
    SyllabusUnit,
    Upload,
    UploadKind,
    UploadStatus,
    User,
    UserRole,
)
from app.pipeline.harness import (
    HarnessBudget,
    _active_api_key,
    redact_secrets,
    run_harness_task,
    translate_answer_from_english,
)
from app.pipeline.nlp import detect_language
from app.security.hashing import hash_secret
from app.security.tokens import create_access_token


def _setup_user_and_unit(isolated_db) -> tuple[User, SyllabusUnit, dict[str, str]]:
    user = User(
        username=f"rag_admin_{uuid.uuid4().hex[:8]}",
        password_hash=hash_secret("Pass!123"),
        login_code_hash=hash_secret("Code!123"),
        role=UserRole.ADMIN,
        institution_name="PS21",
    )
    unit = SyllabusUnit(
        subject="Physics",
        class_name="Class 12",
        unit_title="Optics",
        unit_text="Refraction, lenses, and Snell law.",
    )
    isolated_db.add_all([user, unit])
    isolated_db.commit()
    token = create_access_token(user.id, user.role.value, user.token_version)
    return user, unit, {"Authorization": f"Bearer {token}"}


def test_language_detection_english_devanagari_and_fallback(monkeypatch) -> None:
    """English returns en (including short technical questions); stubbed Devanagari returns hi/mr; fallback works."""
    assert detect_language("Explain the laws of thermodynamics in detail.") == "en"
    assert detect_language("Explain quantum tunneling barrier penetration in alpha decay.") == "en"

    monkeypatch.setattr("app.pipeline.nlp.detect", lambda _txt: "hi")
    assert detect_language("बल और गति के नियम क्या हैं?") == "hi"

    monkeypatch.setattr("app.pipeline.nlp.detect", lambda _txt: "mr")
    assert detect_language("न्यूटनचा दुसरा नियम स्पष्ट करा आणि लिहा.") == "mr"

    def _raise_err(_txt):
        raise LangDetectException(0, "failed")

    monkeypatch.setattr("app.pipeline.nlp.detect", _raise_err)
    assert detect_language("गतीचे नियम काय आहेत आणि ते कसे काम करतात?") == "mr"
    assert detect_language("गति के नियम क्या हैं और कैसे काम करते हैं?") == "hi"


def test_translation_integrity_drops_missing_number_and_warns(monkeypatch, isolated_db) -> None:
    """A stubbed translation dropping a number discards the translation and warns."""
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    get_settings.cache_clear()
    try:
        monkeypatch.setattr(
            "app.pipeline.harness._call_provider_api",
            lambda _prompt, _model: json.dumps(
                {"translated_text": "परीक्षा शुल्क अगले महीने देय है।"}  # dropped 1500
            ),
        )
        text_out, lang_out, warnings = translate_answer_from_english(
            db=isolated_db,
            english_answer="The exam fee is 1500 rupees due on 2026-12-31.",
            target_language="hi",
            budget=HarnessBudget(max_calls=8),
        )
        assert lang_out == "en"
        assert "1500" in text_out
        assert "translation_integrity_failed" in warnings
    finally:
        get_settings.cache_clear()


def test_harness_rules_retry_fallback_output_filter_and_prompt_hash(monkeypatch, isolated_db) -> None:
    """No key uses rules; 1 invalid+1 valid succeeds; 2 invalids fall back; secrets redacted; 64-char hash logged."""

    class _Out(BaseModel):
        message: str

    # 1. No API key -> rules without calling provider
    monkeypatch.setenv("LLM_API_KEY", "")
    get_settings.cache_clear()
    res, src = run_harness_task(
        db=isolated_db,
        task_name="test_no_key",
        prompt_input="hello",
        schema_model=_Out,
        rule_fallback=lambda: {"message": "from-rules"},
    )
    assert src == "rule"
    assert res.message == "from-rules"

    # 2. Invalid JSON once, then valid with secret -> succeeds & redacts secret
    monkeypatch.setenv("LLM_API_KEY", "fake-provider-key")
    get_settings.cache_clear()
    calls = iter(
        [
            "not valid json",
            json.dumps({"message": "Secret is sk-TESTKEY123456789"}),
        ]
    )
    monkeypatch.setattr("app.pipeline.harness._call_provider_api", lambda _p, _m: next(calls))

    res2, src2 = run_harness_task(
        db=isolated_db,
        task_name="test_retry_and_redact",
        prompt_input="SECRET_DO_NOT_STORE_IN_LOG",
        schema_model=_Out,
        rule_fallback=lambda: {"message": "fallback"},
    )
    assert src2 == "llm"
    assert res2.message == "Secret is [REDACTED]"
    assert "[REDACTED]" in redact_secrets("Bearer abcdefghijklmnop sk-TESTKEY123456789")

    # Verify prompt_hash_log has 64-char hex hashes and NO prompt text
    logs = isolated_db.scalars(select(PromptHashLog)).all()
    assert len(logs) >= 2
    for row in logs:
        assert len(row.prompt_sha256) == 64
        assert "SECRET_DO_NOT_STORE_IN_LOG" not in row.prompt_sha256

    # 3. Invalid twice -> falls back to rules
    monkeypatch.setattr("app.pipeline.harness._call_provider_api", lambda _p, _m: "{bad")
    res3, src3 = run_harness_task(
        db=isolated_db,
        task_name="test_double_fail",
        prompt_input="hello",
        schema_model=_Out,
        rule_fallback=lambda: {"message": "rule-after-double-fail"},
    )
    assert src3 == "rule"
    assert res3.message == "rule-after-double-fail"
    get_settings.cache_clear()


def test_pdr_deduplicates_three_children_from_one_parent(monkeypatch, isolated_db) -> None:
    """Three child chunks belonging to one parent_section load that parent once into context."""
    user, unit, headers = _setup_user_and_unit(isolated_db)
    upload = Upload(
        uploaded_by=user.id,
        kind=UploadKind.SYLLABUS,
        file_name="optics_guide.pdf",
        file_sha256="a" * 64,
        class_name=unit.class_name,
        subject=unit.subject,
        unit_title=unit.unit_title,
        row_count=3,
        status=UploadStatus.PARSED,
    )
    isolated_db.add(upload)
    isolated_db.flush()

    parent = ParentSection(
        unit_id=unit.id,
        upload_id=upload.id,
        title="Optics Rules",
        text="PARENT_FULL_CONTEXT: Snell law relates n1*sin(theta1)=n2*sin(theta2).",
        token_estimate=20,
    )
    isolated_db.add(parent)
    isolated_db.flush()

    vec = [1.0] + [0.0] * 383
    for i in range(3):
        isolated_db.add(
            Chunk(
                parent_section_id=parent.id,
                question_id=None,
                text=f"Child snippet {i} about Snell law.",
                language="en",
                embedding=vec,
            )
        )
    isolated_db.commit()

    captured_prompts: list[str] = []
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    get_settings.cache_clear()
    monkeypatch.setattr("app.pipeline.rag.embed_texts", lambda _texts: [vec])

    def _fake_provider(prompt: str, _model: str) -> str:
        captured_prompts.append(prompt)
        return json.dumps(
            {
                "answer": "Snell law is n1*sin(theta1)=n2*sin(theta2).",
                "citations": [{"file": "optics_guide.pdf", "unit": "Optics"}],
            }
        )

    monkeypatch.setattr("app.pipeline.harness._call_provider_api", _fake_provider)

    try:
        with TestClient(app) as client:
            resp = client.post("/ask", headers=headers, json={"query": "What is Snell law?"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["source"] == "bank"
        assert body["map_reduce_used"] is False
        assert len(captured_prompts) == 1
        assert captured_prompts[0].count("PARENT_FULL_CONTEXT:") == 1
    finally:
        get_settings.cache_clear()


def test_budget_overrun_triggers_map_reduce(monkeypatch, isolated_db) -> None:
    """Context exceeding CONTEXT_BUDGET_RATIO * MAX_CONTEXT_TOKENS triggers Map-Reduce."""
    user, unit, headers = _setup_user_and_unit(isolated_db)
    upload = Upload(
        uploaded_by=user.id,
        kind=UploadKind.SYLLABUS,
        file_name="big_handbook.pdf",
        file_sha256="b" * 64,
        class_name=unit.class_name,
        subject=unit.subject,
        unit_title=unit.unit_title,
        row_count=2,
        status=UploadStatus.PARSED,
    )
    isolated_db.add(upload)
    isolated_db.flush()

    vec = [1.0] + [0.0] * 383
    for i in range(2):
        big_text = f"Section {i} fee is 2500. " + ("detail " * 200)
        parent = ParentSection(
            unit_id=unit.id,
            upload_id=upload.id,
            title=f"Section {i}",
            text=big_text,
            token_estimate=len(big_text) // 4,
        )
        isolated_db.add(parent)
        isolated_db.flush()
        isolated_db.add(
            Chunk(
                parent_section_id=parent.id,
                question_id=None,
                text=f"Fee chunk {i} is 2500",
                language="en",
                embedding=vec,
            )
        )
    isolated_db.commit()

    monkeypatch.setenv("MAX_CONTEXT_TOKENS", "100")
    monkeypatch.setenv("CONTEXT_BUDGET_RATIO", "0.5")
    monkeypatch.setenv("MAP_REDUCE_ENABLED", "true")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    get_settings.cache_clear()

    monkeypatch.setattr("app.pipeline.rag.embed_texts", lambda _texts: [vec])

    def _fake_api(prompt: str, _model: str) -> str:
        if "map_summarize_parent" in prompt:
            return json.dumps({"summary": "Fee is 2500."})
        return json.dumps(
            {
                "answer": "The fee is 2500.",
                "citations": [{"file": "big_handbook.pdf", "unit": "Optics"}],
            }
        )

    monkeypatch.setattr("app.pipeline.harness._call_provider_api", _fake_api)

    try:
        with TestClient(app) as client:
            resp = client.post("/ask", headers=headers, json={"query": "What is the fee?"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["map_reduce_used"] is True
        assert body["source"] == "bank"
    finally:
        get_settings.cache_clear()


def test_ask_draft_approve_and_reask_from_bank(monkeypatch, isolated_db) -> None:
    """Low/no match creates a draft question; approving it makes re-ask answer from bank."""
    user, _unit, headers = _setup_user_and_unit(isolated_db)
    monkeypatch.setenv("LLM_API_KEY", "")
    get_settings.cache_clear()

    vec_query = [1.0] + [0.0] * 383
    monkeypatch.setattr("app.pipeline.rag.embed_texts", lambda _texts: [vec_query])

    try:
        with TestClient(app) as client:
            draft_resp = client.post(
                "/ask",
                headers=headers,
                json={"query": "Derive the thin lens formula."},
            )
            assert draft_resp.status_code == 200
            d_body = draft_resp.json()
            assert d_body["source"] == "draft"
            assert d_body["question_id"] is not None
            qid = d_body["question_id"]

            # Before approval, re-asking still does not pull unapproved draft into bank
            approve_resp = client.post(f"/questions/{qid}/approve", headers=headers)
            assert approve_resp.status_code == 200
            assert approve_resp.json()["status"] == "approved"

            bank_resp = client.post(
                "/ask",
                headers=headers,
                json={"query": "Derive the thin lens formula."},
            )
            assert bank_resp.status_code == 200
            b_body = bank_resp.json()
            assert b_body["source"] == "bank"
            assert len(b_body["citations"]) >= 1
            assert isinstance(b_body["latency_ms"], int)

        ask_rows = isolated_db.scalars(
            select(AskLog).where(AskLog.user_id == user.id).order_by(AskLog.id.asc())
        ).all()
        assert len(ask_rows) == 2
        assert all(r.latency_ms >= 0 for r in ask_rows)
    finally:
        get_settings.cache_clear()


def test_primary_429_falls_back_to_secondary_and_keys_redacted(monkeypatch, isolated_db) -> None:
    """HTTP 429 on PRIMARY falls back to SECONDARY; 401 does not; keys never appear in output."""

    class _Out(BaseModel):
        answer: str

    primary_secret = "gsk_PRIMARY_TEST_KEY_999"
    secondary_secret = "gsk_SECONDARY_TEST_KEY_888"
    monkeypatch.setenv("LLM_API_KEY_PRIMARY", primary_secret)
    monkeypatch.setenv("LLM_API_KEY_SECONDARY", secondary_secret)
    get_settings.cache_clear()

    seen_keys: list[str] = []

    def _fake_call(_prompt: str, _model: str) -> str:
        used_key = _active_api_key.get()
        seen_keys.append("primary" if used_key == primary_secret else "secondary")
        if used_key == primary_secret:
            req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
            resp = httpx.Response(429, request=req)
            raise httpx.HTTPStatusError("rate limited", request=req, response=resp)
        return json.dumps({"answer": f"ok using {secondary_secret}"})

    monkeypatch.setattr("app.pipeline.harness._call_provider_api", _fake_call)

    budget = HarnessBudget(max_calls=5)
    result, src = run_harness_task(
        db=isolated_db,
        task_name="test_429_fallback",
        prompt_input="test",
        schema_model=_Out,
        rule_fallback=lambda: {"answer": "fallback"},
        budget=budget,
    )
    assert src == "llm"
    assert seen_keys == ["primary", "secondary"]
    assert budget.key_labels_used == ["secondary"]
    assert secondary_secret not in result.answer
    assert primary_secret not in result.answer
    assert "[REDACTED]" in result.answer

    # 401 must NOT fall back to secondary
    def _fake_401(_prompt: str, _model: str) -> str:
        used_key = _active_api_key.get()
        seen_keys.append("primary" if used_key == primary_secret else "secondary")
        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        resp = httpx.Response(401, request=req)
        raise httpx.HTTPStatusError("unauthorized", request=req, response=resp)

    seen_keys.clear()
    monkeypatch.setattr("app.pipeline.harness._call_provider_api", _fake_401)
    res_401, src_401 = run_harness_task(
        db=isolated_db,
        task_name="test_401_no_fallback",
        prompt_input="test",
        schema_model=_Out,
        rule_fallback=lambda: {"answer": "fallback-401"},
    )
    assert src_401 == "rule"
    assert res_401.answer == "fallback-401"
    assert all(lbl == "primary" for lbl in seen_keys)


def test_draft_and_null_question_id_semantics(monkeypatch, isolated_db) -> None:
    """Bank answers return question_id=None; include_drafts=True preserves source='draft' and question_id."""
    _user, unit, headers = _setup_user_and_unit(isolated_db)
    vec = [1.0] + [0.0] * 383
    monkeypatch.setattr("app.pipeline.rag.embed_texts", lambda _texts: [vec])

    with TestClient(app) as client:
        r_draft = client.post("/ask", headers=headers, json={"query": "Explain interference of light."})
        assert r_draft.status_code == 200
        draft_body = r_draft.json()
        assert draft_body["source"] == "draft"
        assert draft_body["question_id"] is not None
        draft_qid = draft_body["question_id"]

        # When include_drafts=True matches an unapproved draft, source remains 'draft' with question_id
        r_inc = client.post(
            "/ask",
            headers=headers,
            json={"query": "Explain interference of light.", "include_drafts": True},
        )
        assert r_inc.status_code == 200
        inc_body = r_inc.json()
        assert inc_body["source"] == "draft"
        assert inc_body["question_id"] == draft_qid
        assert "draft_chunks_included" in inc_body["warnings"]

        # Approve and re-ask -> source='bank' and question_id is null (None)
        assert client.post(f"/questions/{draft_qid}/approve", headers=headers).status_code == 200
        r_bank = client.post("/ask", headers=headers, json={"query": "Explain interference of light."})
        assert r_bank.status_code == 200
        bank_body = r_bank.json()
        assert bank_body["source"] == "bank"
        assert bank_body["question_id"] is None


def test_ask_strips_uuids_hashes_and_file_paths(monkeypatch, isolated_db) -> None:
    """Quick-Ask answers must never leak UUIDs, hashes, question_id labels, or server paths."""
    user, unit, headers = _setup_user_and_unit(isolated_db)
    vec = [1.0] + [0.0] * 383
    monkeypatch.setattr("app.pipeline.rag.embed_texts", lambda _texts: [vec])

    upload = Upload(
        uploaded_by=user.id,
        kind=UploadKind.SYLLABUS,
        file_name="C:\\uploads\\Physics_Book.pdf",
        file_sha256="a" * 64,
        class_name=unit.class_name,
        subject=unit.subject,
        unit_title=unit.unit_title,
        row_count=1,
        status=UploadStatus.PARSED,
    )
    isolated_db.add(upload)
    isolated_db.flush()

    parent = ParentSection(
        unit_id=unit.id,
        upload_id=upload.id,
        title="Optics",
        text="Snell's law relates the angles of incidence and refraction.",
        token_estimate=12,
    )
    isolated_db.add(parent)
    isolated_db.flush()

    isolated_db.add(
        Chunk(
            parent_section_id=parent.id,
            text="Snell's law relates angles.",
            language="en",
            embedding=vec,
        )
    )
    isolated_db.flush()

    fake_uuid = "123e4567-e89b-12d3-a456-426614174000"
    fake_hash = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    from app.pipeline.rag import GroundedAnswerSchema

    def _leaky_harness(**_kwargs):
        return (
            GroundedAnswerSchema(
                answer=(
                    f"## Optics Note\nSnell's law uses refractive index.\n"
                    f"question_id={fake_uuid} source: bank sha256: {fake_hash}\n"
                    f"File: C:\\secret\\uploads\\Physics_Book.pdf and /srv/app/bank/file.pdf"
                ),
                citations=[],
            ),
            "llm",
        )

    monkeypatch.setattr("app.pipeline.rag.run_harness_task", _leaky_harness)

    with TestClient(app) as client:
        resp = client.post("/ask", headers=headers, json={"query": "What is Snell's law?"})
        assert resp.status_code == 200
        body = resp.json()
        ans = body["answer"]
        assert "Snell's law" in ans
        assert not re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", ans)
        assert not re.search(r"[0-9a-fA-F]{24,}", ans)
        assert "question_id" not in ans.lower()
        assert "sha" not in ans.lower()
        assert "hash" not in ans.lower()
        assert "C:\\" not in ans
        assert "/srv/app/" not in ans
        assert body["citations"][0]["file"] == "Physics_Book.pdf"
        assert body["timings_ms"]["translate_query_ms"] == 0.0
        assert body["timings_ms"]["translate_answer_ms"] == 0.0


def test_ask_stream_emits_delta_done_and_timings(monkeypatch, isolated_db) -> None:
    """POST /ask/stream streams sanitized Markdown deltas, done payload, and stage timings."""
    user, unit, headers = _setup_user_and_unit(isolated_db)
    vec = [0.0, 1.0] + [0.0] * 382
    monkeypatch.setattr("app.pipeline.rag.embed_texts", lambda _texts: [vec])

    upload = Upload(
        uploaded_by=user.id,
        kind=UploadKind.SYLLABUS,
        file_name="Physics_Book.pdf",
        file_sha256="b" * 64,
        class_name=unit.class_name,
        subject=unit.subject,
        unit_title=unit.unit_title,
        row_count=1,
        status=UploadStatus.PARSED,
    )
    isolated_db.add(upload)
    isolated_db.flush()

    parent = ParentSection(
        unit_id=unit.id,
        upload_id=upload.id,
        title="Marks Distribution",
        text="| Unit | Marks |\n|---|---|\n| Unit 1 | 20 |",
        token_estimate=16,
    )
    isolated_db.add(parent)
    isolated_db.flush()

    isolated_db.add(
        Chunk(
            parent_section_id=parent.id,
            text="Unit 1 carries 20 marks.",
            language="en",
            embedding=vec,
        )
    )
    isolated_db.flush()

    # Force streaming generator path with dummy key check & streamed chunks
    monkeypatch.setenv("LLM_API_KEY_PRIMARY", "dummy-test-key")
    get_settings.cache_clear()

    def _fake_stream(**_kwargs):
        def _gen():
            yield "## Marks Summary\n\n"
            yield "| Unit | Marks |\n|---|---|\n| Unit 1 | 20 |"
            yield "\nquestion_id: 123e4567-e89b-12d3-a456-426614174000"
        return _gen(), "llm"

    monkeypatch.setattr("app.pipeline.rag.stream_provider_with_fallback", _fake_stream)

    try:
        with TestClient(app) as client:
            with client.stream(
                "POST",
                "/ask/stream",
                headers=headers,
                json={"query": "Show unit marks in a table."},
            ) as resp:
                assert resp.status_code == 200
                raw_text = "".join(resp.iter_text())
    finally:
        get_settings.cache_clear()

    assert "event: meta" in raw_text
    assert "event: delta" in raw_text
    assert "event: done" in raw_text
    assert "123e4567-e89b-12d3-a456-426614174000" not in raw_text
    delta_only = raw_text.split("event: delta", 1)[1].split("event: done")[0]
    assert "question_id" not in delta_only.lower()

    done_line = [ln for ln in raw_text.splitlines() if ln.startswith("data:")][-1]
    done_obj = json.loads(done_line[5:].strip())
    assert "| Unit | Marks |" in done_obj["answer"]
    for stage in (
        "guard_ms",
        "detect_ms",
        "translate_query_ms",
        "embed_ms",
        "vector_search_ms",
        "llm_ms",
        "translate_answer_ms",
        "save_history_ms",
    ):
        assert stage in done_obj["timings_ms"]
