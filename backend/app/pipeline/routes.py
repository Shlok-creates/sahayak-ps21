"""Phase 3 API routes: /upload, /questions/{id}/approve, and /ask."""

from datetime import datetime, timedelta, timezone
import io
import json
import time
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import (
    ChatMessage,
    Chunk,
    Course,
    Division,
    Paper,
    PaperStatus,
    ParentSection,
    Question,
    QuestionStatus,
    SchoolClass,
    SyllabusUnit,
    Upload,
    UploadKind,
    UploadStatus,
    User,
    UserRole,
)
from app.pipeline.chunking import chunk_blocks
from app.pipeline.harness import HarnessBudget
from app.pipeline.nlp import detect_language, embed_texts
from app.pipeline.parsers import parse_uploaded_bytes
from app.pipeline.rag import answer_query_with_rag, sanitize_user_answer, stream_query_with_rag
from app.pipeline.repeat_guard import check_repeat_guard
from app.pipeline.tagging import tag_question
from app.security.audit import write_audit_log
from app.security.deps import get_current_user
from app.security.injection_guard import GuardBlocked, guard_text

pipeline_router = APIRouter(tags=["pipeline"])
reference_router = APIRouter(prefix="/reference", tags=["reference"])

YEAR_LEVELS = ["FY", "SY", "TY"]


@reference_router.get("/courses")
def list_reference_courses(db: Session = Depends(get_db)):
    """Public reference list of graduation courses."""
    rows = db.scalars(select(Course).order_by(Course.id.asc())).all()
    return [{"id": r.id, "name": r.name} for r in rows]


class AddCourseRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)


@reference_router.post("/courses", status_code=status.HTTP_201_CREATED)
def add_reference_course(
    payload: AddCourseRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Allow signed-in users to add a missing course to the courses table."""
    cleaned = payload.name.strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Course name cannot be empty.",
        )
    existing = db.scalar(select(Course).where(func.lower(Course.name) == cleaned.lower()))
    if existing is not None:
        return {"id": existing.id, "name": existing.name}

    course = Course(name=cleaned)
    db.add(course)
    db.flush()
    write_audit_log(
        db,
        actor_id=current_user.id,
        action="course_added",
        target=f"course:{course.id}",
        details={"name": course.name},
    )
    db.commit()
    db.refresh(course)
    return {"id": course.id, "name": course.name}


@reference_router.get("/classes")
def list_reference_classes(db: Session = Depends(get_db)):
    """Public reference list of classes (Nursery through Class 12)."""
    rows = db.scalars(select(SchoolClass).order_by(SchoolClass.id.asc())).all()
    return [{"id": r.id, "name": r.name} for r in rows]


@reference_router.get("/divisions")
def list_reference_divisions(db: Session = Depends(get_db)):
    """Public reference list of divisions."""
    rows = db.scalars(select(Division).order_by(Division.id.asc())).all()
    return [{"id": r.id, "name": r.name} for r in rows]


@reference_router.get("/year-levels")
def list_reference_year_levels():
    """Public reference list of year levels."""
    return [{"id": y, "name": y} for y in YEAR_LEVELS]


class AskRequest(BaseModel):
    query: str = Field(min_length=1)
    include_drafts: bool = False


def _match_syllabus_unit_or_409(
    db: Session,
    *,
    class_name: str,
    subject: str,
    unit_title: str,
) -> SyllabusUnit:
    """Match class_name, subject, and unit_title case-insensitively; auto-create numeric units, 409 on text miss."""
    cleaned_class = class_name.strip()
    cleaned_subject = subject.strip()
    cleaned_unit = unit_title.strip()

    exact = db.scalar(
        select(SyllabusUnit).where(
            func.lower(SyllabusUnit.class_name) == cleaned_class.lower(),
            func.lower(SyllabusUnit.subject) == cleaned_subject.lower(),
            func.lower(SyllabusUnit.unit_title) == cleaned_unit.lower(),
        )
    )
    if exact is not None:
        return exact

    if cleaned_unit.isdigit():
        created = SyllabusUnit(
            class_name=cleaned_class,
            subject=cleaned_subject,
            unit_title=cleaned_unit,
            unit_text=f"Unit {cleaned_unit}",
        )
        db.add(created)
        db.flush()
        return created

    candidates = db.scalars(
        select(SyllabusUnit)
        .where(
            func.lower(SyllabusUnit.class_name) == cleaned_class.lower(),
            func.lower(SyllabusUnit.subject) == cleaned_subject.lower(),
        )
        .limit(10)
    ).all()
    if not candidates:
        candidates = db.scalars(select(SyllabusUnit).limit(10)).all()

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "message": "No exact syllabus unit match found.",
            "closest_units": [
                {
                    "id": str(u.id),
                    "class_name": u.class_name,
                    "subject": u.subject,
                    "unit_title": u.unit_title,
                }
                for u in candidates
            ],
        },
    )


@pipeline_router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    kind: UploadKind = Form(...),
    class_name: str = Form(...),
    subject: str = Form(...),
    unit_title: str = Form(...),
    course_id: int | None = Form(default=None),
    year_level: str | None = Form(default=None),
    class_id: int | None = Form(default=None),
    division_id: int | None = Form(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Validate, parse, guard, chunk, embed, tag, and index an uploaded file in memory."""
    cleaned_year: str | None = None
    if year_level is not None and year_level.strip():
        cleaned_year = year_level.strip().upper()
        if cleaned_year not in YEAR_LEVELS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="year_level must be one of FY, SY, TY.",
            )
    if course_id is not None and db.get(Course, course_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    if class_id is not None and db.get(SchoolClass, class_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Class not found")
    if division_id is not None and db.get(Division, division_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Division not found")

    settings = get_settings()
    raw_bytes = await file.read()
    parsed = parse_uploaded_bytes(
        file.filename or "",
        raw_bytes,
        max_mb=settings.upload_max_mb,
    )

    # Guard every extracted cell before any LLM or DB insertion
    for cell in parsed.cells:
        try:
            guard_text(cell, parsed.file_name, db=db, actor_id=current_user.id)
        except GuardBlocked as exc:
            db.add(
                Upload(
                    uploaded_by=current_user.id,
                    kind=kind,
                    file_name=parsed.file_name,
                    file_sha256=parsed.file_sha256,
                    class_name=class_name.strip(),
                    subject=subject.strip(),
                    unit_title=unit_title.strip(),
                    row_count=0,
                    status=UploadStatus.REJECTED,
                    course_id=course_id,
                    year_level=cleaned_year,
                    class_id=class_id,
                    division_id=division_id,
                )
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Upload rejected by prompt-injection guard.",
            ) from exc

    unit = _match_syllabus_unit_or_409(
        db,
        class_name=class_name,
        subject=subject,
        unit_title=unit_title,
    )

    upload_record = Upload(
        uploaded_by=current_user.id,
        kind=kind,
        file_name=parsed.file_name,
        file_sha256=parsed.file_sha256,
        class_name=unit.class_name,
        subject=unit.subject,
        unit_title=unit.unit_title,
        row_count=parsed.row_count,
        status=UploadStatus.PARSED,
        course_id=course_id,
        year_level=cleaned_year,
        class_id=class_id,
        division_id=division_id,
    )
    db.add(upload_record)
    db.flush()

    sections = chunk_blocks(
        parsed.blocks,
        default_title=unit.unit_title,
        mode=settings.chunking_mode.strip().lower(),
        treat_rows_as_questions=(kind == UploadKind.QUESTION_BANK),
    )

    budget = HarnessBudget(max_calls=50)
    all_child_texts = [c.text for s in sections for c in s.children]
    embeddings = embed_texts(all_child_texts) if all_child_texts else []
    emb_idx = 0

    inserted_parents = 0
    inserted_chunks = 0
    inserted_questions = 0
    skipped_duplicates = 0
    yellow_flagged = 0
    tag_sources: set[str] = set()

    for sec in sections:
        parent_row = ParentSection(
            unit_id=unit.id,
            upload_id=upload_record.id,
            title=sec.title,
            text=sec.text,
            token_estimate=sec.token_estimate,
        )
        db.add(parent_row)
        db.flush()
        inserted_parents += 1

        for child in sec.children:
            vec = embeddings[emb_idx]
            emb_idx += 1
            lang = detect_language(child.text)
            q_id: uuid.UUID | None = None

            if child.is_question:
                repeat_res = check_repeat_guard(
                    db,
                    question_text=child.text,
                    embedding=vec,
                )
                if not repeat_res.should_insert:
                    skipped_duplicates += 1
                    continue

                bloom, difficulty, reason, _lo_id, tag_src = tag_question(
                    db=db,
                    unit_id=unit.id,
                    question_text=child.text,
                    marks=child.marks,
                    bloom_hint=child.bloom_level,
                    budget=budget,
                )
                tag_sources.add(tag_src)
                q_row = Question(
                    unit_id=unit.id,
                    question_text=child.text,
                    marks=child.marks if child.marks and child.marks > 0 else 2,
                    bloom_level=bloom,
                    difficulty=difficulty,
                    difficulty_reason=reason,
                    source_file=parsed.file_name,
                    source_unit=child.unit or unit.unit_title,
                    text_sha256=repeat_res.text_sha256,
                    embedding=vec,
                    status=QuestionStatus.DRAFT,
                    created_by=current_user.id,
                    language=lang,
                    needs_review=repeat_res.needs_review,
                )
                db.add(q_row)
                db.flush()
                q_id = q_row.id
                inserted_questions += 1
                if repeat_res.needs_review:
                    yellow_flagged += 1

            db.add(
                Chunk(
                    parent_section_id=parent_row.id,
                    question_id=q_id,
                    text=child.text,
                    language=lang,
                    embedding=vec,
                )
            )
            inserted_chunks += 1

    write_audit_log(
        db,
        actor_id=current_user.id,
        action="file_uploaded",
        target=f"upload:{upload_record.id}",
        details={
            "kind": kind.value,
            "row_count": parsed.row_count,
            "questions_inserted": inserted_questions,
            "skipped_duplicates": skipped_duplicates,
        },
    )
    db.commit()

    return {
        "upload_id": str(upload_record.id),
        "file_name": parsed.file_name,
        "file_sha256": parsed.file_sha256,
        "row_count": parsed.row_count,
        "parent_sections": inserted_parents,
        "chunks_created": inserted_chunks,
        "questions_created": inserted_questions,
        "duplicates_skipped": skipped_duplicates,
        "yellow_flagged": yellow_flagged,
        "tagging_sources": sorted(tag_sources),
        "course_id": course_id,
        "year_level": cleaned_year,
        "class_id": class_id,
        "division_id": division_id,
    }


@pipeline_router.get("/uploads")
def list_uploads(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List parsed uploads for the Downloads section (admin sees own; super_admin sees all)."""
    stmt = (
        select(Upload)
        .where(Upload.status == UploadStatus.PARSED)
        .order_by(Upload.created_at.desc())
    )
    if current_user.role != UserRole.SUPER_ADMIN:
        stmt = stmt.where(Upload.uploaded_by == current_user.id)

    rows = db.scalars(stmt.limit(100)).all()
    courses_map = {c.id: c.name for c in db.scalars(select(Course)).all()}
    classes_map = {c.id: c.name for c in db.scalars(select(SchoolClass)).all()}
    divs_map = {d.id: d.name for d in db.scalars(select(Division)).all()}

    return [
        {
            "id": str(r.id),
            "file_name": r.file_name,
            "kind": r.kind.value,
            "class_name": r.class_name,
            "subject": r.subject,
            "unit_title": r.unit_title,
            "course_id": r.course_id,
            "course_name": courses_map.get(r.course_id) if r.course_id else None,
            "year_level": r.year_level,
            "class_id": r.class_id,
            "school_class_name": classes_map.get(r.class_id) if r.class_id else r.class_name,
            "division_id": r.division_id,
            "division_name": divs_map.get(r.division_id) if r.division_id else None,
            "row_count": r.row_count,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@pipeline_router.get("/uploads/{upload_id}/download")
def download_upload_extract(
    upload_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Generate a downloadable PDF summary of extracted sections for a parsed upload (never kept on disk)."""
    upload = db.get(Upload, upload_id)
    if upload is None or upload.status != UploadStatus.PARSED:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Upload not found")
    if current_user.role != UserRole.SUPER_ADMIN and upload.uploaded_by != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not permitted to access this upload")

    sections = db.scalars(
        select(ParentSection)
        .where(ParentSection.upload_id == upload.id)
        .order_by(ParentSection.created_at.asc())
    ).all()

    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=letter)
    width, height = letter
    y = height - 54
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawString(50, y, f"Sahayak Material Extract: {upload.file_name}")
    y -= 18
    pdf.setFont("Helvetica", 10)
    pdf.drawString(50, y, f"Class: {upload.class_name} | Subject: {upload.subject} | Unit: {upload.unit_title}")
    y -= 22

    for idx, sec in enumerate(sections, start=1):
        if y < 90:
            pdf.showPage()
            y = height - 54
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(50, y, f"Section {idx}: {sec.title[:80]}")
        y -= 14
        pdf.setFont("Helvetica", 9)
        for line in sec.text.splitlines():
            line_clean = line.strip()
            if not line_clean:
                continue
            for start in range(0, len(line_clean), 92):
                if y < 70:
                    pdf.showPage()
                    y = height - 54
                    pdf.setFont("Helvetica", 9)
                pdf.drawString(58, y, line_clean[start : start + 92])
                y -= 12
        y -= 6

    pdf.save()
    out_bytes = buf.getvalue()
    safe_base = upload.file_name.rsplit(".", 1)[0]
    return Response(
        content=out_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{safe_base}_extract.pdf"'},
    )


@pipeline_router.post("/questions/{question_id}/approve")
def approve_question(
    question_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Approve a draft question for inclusion in Quick-Ask bank retrieval."""
    question = db.get(Question, question_id)
    if question is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found")

    question.status = QuestionStatus.APPROVED
    question.approved_by = current_user.id
    question.approved_at = datetime.now(timezone.utc)

    write_audit_log(
        db,
        actor_id=current_user.id,
        action="question_approved",
        target=f"question:{question.id}",
    )
    db.commit()
    return {
        "id": str(question.id),
        "status": question.status.value,
        "approved_by": str(question.approved_by),
        "approved_at": question.approved_at.isoformat(),
    }


@pipeline_router.post("/ask")
def ask_question(
    payload: AskRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Multilingual Quick-Ask endpoint backed by PDR, Map-Reduce, and grounded generation."""
    t_guard = time.perf_counter()
    try:
        guard_text(
            payload.query,
            f"ask_user:{current_user.id}",
            db=db,
            actor_id=current_user.id,
        )
    except GuardBlocked as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Query rejected by prompt-injection guard.",
        ) from exc
    guard_ms = (time.perf_counter() - t_guard) * 1000

    res = answer_query_with_rag(
        db=db,
        user_id=current_user.id,
        query=payload.query,
        include_drafts=payload.include_drafts,
        guard_ms=guard_ms,
    )
    t_hist = time.perf_counter()
    now = datetime.now(timezone.utc)
    q_uuid = uuid.UUID(res["question_id"]) if res.get("question_id") else None
    clean_answer = sanitize_user_answer(res.get("answer", ""))
    db.add(
        ChatMessage(
            user_id=current_user.id,
            role="user",
            content=payload.query.strip(),
            language=res.get("detected_language", "en"),
            citations=[],
            created_at=now,
        )
    )
    db.add(
        ChatMessage(
            user_id=current_user.id,
            role="assistant",
            content=clean_answer,
            language=res.get("answer_language", "en"),
            source=res.get("source"),
            question_id=q_uuid,
            citations=res.get("citations", []),
            created_at=now + timedelta(milliseconds=1),
        )
    )
    db.commit()
    chat_save_ms = (time.perf_counter() - t_hist) * 1000
    if isinstance(res.get("timings_ms"), dict):
        res["timings_ms"]["save_history_ms"] = round(
            float(res["timings_ms"].get("save_history_ms", 0.0)) + chat_save_ms, 1
        )
    res["answer"] = clean_answer
    return res


@pipeline_router.post("/ask/stream")
def ask_question_stream(
    payload: AskRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Streaming SSE Quick-Ask endpoint delivering progressive words plus stage timings."""
    t_guard = time.perf_counter()
    try:
        guard_text(
            payload.query,
            f"ask_user:{current_user.id}",
            db=db,
            actor_id=current_user.id,
        )
    except GuardBlocked as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Query rejected by prompt-injection guard.",
        ) from exc
    guard_ms = (time.perf_counter() - t_guard) * 1000

    def _event_generator():
        for evt in stream_query_with_rag(
            db=db,
            user_id=current_user.id,
            query=payload.query,
            include_drafts=payload.include_drafts,
            guard_ms=guard_ms,
        ):
            name = evt["event"]
            data = evt["data"]
            if name == "done":
                t_hist = time.perf_counter()
                now = datetime.now(timezone.utc)
                q_uuid = uuid.UUID(data["question_id"]) if data.get("question_id") else None
                clean_answer = sanitize_user_answer(data.get("answer", ""))
                db.add(
                    ChatMessage(
                        user_id=current_user.id,
                        role="user",
                        content=payload.query.strip(),
                        language=data.get("detected_language", "en"),
                        citations=[],
                        created_at=now,
                    )
                )
                db.add(
                    ChatMessage(
                        user_id=current_user.id,
                        role="assistant",
                        content=clean_answer,
                        language=data.get("answer_language", "en"),
                        source=data.get("source"),
                        question_id=q_uuid,
                        citations=data.get("citations", []),
                        created_at=now + timedelta(milliseconds=1),
                    )
                )
                db.commit()
                chat_save_ms = (time.perf_counter() - t_hist) * 1000
                timings = data.get("timings_ms")
                if isinstance(timings, dict):
                    timings["save_history_ms"] = round(
                        float(timings.get("save_history_ms", 0.0)) + chat_save_ms, 1
                    )
                data["answer"] = clean_answer
            yield f"event: {name}\ndata: {json.dumps(data)}\n\n"

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@pipeline_router.get("/ask/history")
def list_ask_history(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return the signed-in user's Quick Question history (newest first)."""
    rows = db.scalars(
        select(ChatMessage)
        .where(ChatMessage.user_id == current_user.id)
        .order_by(ChatMessage.created_at.desc())
        .limit(200)
    ).all()
    return [
        {
            "id": str(r.id),
            "role": r.role,
            "content": sanitize_user_answer(r.content) if r.role == "assistant" else r.content,
            "language": r.language,
            "source": r.source,
            "question_id": str(r.question_id) if r.question_id else None,
            "citations": r.citations,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@pipeline_router.get("/dashboard/summary")
def dashboard_summary(
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return live aggregate counts for the workspace Overview screen."""
    paper_rows = db.execute(
        select(Paper.status, func.count(Paper.id)).group_by(Paper.status)
    ).all()
    papers_by_status = {s.value: 0 for s in PaperStatus}
    for st, cnt in paper_rows:
        papers_by_status[st.value] = int(cnt)

    question_rows = db.execute(
        select(Question.status, func.count(Question.id)).group_by(Question.status)
    ).all()
    questions_by_status = {s.value: 0 for s in QuestionStatus}
    for st, cnt in question_rows:
        questions_by_status[st.value] = int(cnt)

    uploads_count = int(db.scalar(select(func.count(Upload.id))) or 0)
    chunks_count = int(db.scalar(select(func.count(Chunk.id))) or 0)

    return {
        "papers_by_status": papers_by_status,
        "questions_by_status": questions_by_status,
        "uploads_count": uploads_count,
        "chunks_count": chunks_count,
    }


@pipeline_router.get("/units")
def list_syllabus_units(
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return syllabus units for upload and blueprint selection dropdowns."""
    units = db.scalars(
        select(SyllabusUnit).order_by(
            SyllabusUnit.class_name.asc(),
            SyllabusUnit.subject.asc(),
            SyllabusUnit.unit_title.asc(),
        )
    ).all()
    return [
        {
            "id": str(u.id),
            "class_name": u.class_name,
            "subject": u.subject,
            "unit_title": u.unit_title,
        }
        for u in units
    ]


@pipeline_router.get("/questions")
def list_questions(
    status_filter: str | None = Query(default=None, alias="status"),
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List questions, optionally filtered by status ('draft' or 'approved')."""
    stmt = select(Question).order_by(Question.created_at.desc())
    if status_filter is not None and status_filter.strip():
        try:
            mapped = QuestionStatus(status_filter.strip().lower())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid question status filter: {status_filter}",
            ) from exc
        stmt = stmt.where(Question.status == mapped)

    rows = db.scalars(stmt.limit(200)).all()
    return [
        {
            "id": str(q.id),
            "question_text": q.question_text,
            "status": q.status.value,
            "unit_id": str(q.unit_id),
            "difficulty": q.difficulty.value,
            "needs_review": q.needs_review,
        }
        for q in rows
    ]
