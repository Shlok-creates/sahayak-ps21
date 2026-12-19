"""Phase 4 routes: blueprint generation, draft/final PDF export, approval, and verification."""

from datetime import datetime, timezone
import hmac
import re
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.export.pdf_export import (
    RenderableQuestion,
    compute_hmac,
    compute_sha256,
    render_paper_pdf,
    verify_hmac,
)
from app.models import (
    Course,
    Division,
    ExportedPaperHash,
    Paper,
    PaperExportType,
    PaperItem,
    PaperStatus,
    Question,
    QuestionStatus,
    SchoolClass,
    SecurityAlertType,
    SyllabusUnit,
    User,
    UserRole,
)
from app.pipeline.solver import InsufficientCandidatesError, solve_paper_blueprint
from app.security.alerts import record_alert, send_plain_email
from app.security.audit import write_audit_log
from app.security.deps import get_current_user, require_super_admin
from app.security.injection_guard import GuardBlocked, guard_text

export_router = APIRouter(prefix="/papers", tags=["papers"])
overview_router = APIRouter(prefix="/overview", tags=["overview"])

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_YEAR_LEVELS = {"FY", "SY", "TY"}


class DifficultyTargets(BaseModel):
    easy: int = Field(ge=0, le=100)
    medium: int = Field(ge=0, le=100)
    hard: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _check_sum(self):
        if self.easy + self.medium + self.hard != 100:
            raise ValueError("Difficulty percentages must sum to 100.")
        return self


class RejectPaperRequest(BaseModel):
    feedback: str = Field(min_length=10, max_length=500)

    @field_validator("feedback")
    @classmethod
    def _strip_and_validate(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 10 or len(cleaned) > 500:
            raise ValueError("Feedback must be between 10 and 500 characters.")
        return cleaned


class BlueprintRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    class_name: str = Field(default="")
    subject: str = Field(default="")
    total_marks: int = Field(ge=10, le=300)
    sets: int = Field(ge=1, le=3)
    difficulty: DifficultyTargets
    unit_percentages: dict[uuid.UUID, int] | None = None
    unit_ids: list[uuid.UUID] | None = None
    unit_numbers: list[str] | None = None
    course_id: int | None = None
    year_level: str | None = None
    class_id: int | None = None
    division_id: int | None = None

    @model_validator(mode="after")
    def _check_units(self):
        if self.unit_percentages is not None:
            if not self.unit_percentages:
                raise ValueError("unit_percentages cannot be empty if provided.")
            if any(v < 0 or v > 100 for v in self.unit_percentages.values()):
                raise ValueError("Each unit percentage must be between 0 and 100.")
            if sum(self.unit_percentages.values()) != 100:
                raise ValueError("unit_percentages must sum to 100.")
        if (
            self.unit_percentages is None
            and not self.unit_ids
            and not self.unit_numbers
            and (not self.class_name.strip() or not self.subject.strip())
            and (self.class_id is None and self.course_id is None)
        ):
            raise ValueError("Provide unit_ids, unit_numbers, unit_percentages, class_name/subject, or class_id/course_id.")
        return self


def _safe_slug(title: str) -> str:
    cleaned = _SLUG_RE.sub("_", title.strip()).strip("_")
    return cleaned[:60] or "exam_paper"


def _load_paper_render_payload(
    db: Session,
    paper: Paper,
) -> tuple[str, dict[str, list[RenderableQuestion]]]:
    creator = db.get(User, paper.created_by)
    institution_name = creator.institution_name if creator is not None else "Sahayak Institution"

    rows = db.execute(
        select(PaperItem, Question)
        .join(Question, PaperItem.question_id == Question.id)
        .where(PaperItem.paper_id == paper.id)
        .order_by(PaperItem.set_label.asc(), PaperItem.position.asc())
    ).all()

    sets_items: dict[str, list[RenderableQuestion]] = {}
    for item, question in rows:
        sets_items.setdefault(item.set_label, []).append(
            RenderableQuestion(
                position=item.position,
                question_text=question.question_text,
                marks=item.marks,
                source_file=question.source_file,
                source_unit=question.source_unit,
            )
        )
    return institution_name, sets_items


@export_router.get("")
def list_papers(
    status_filter: str | None = Query(default=None, alias="status"),
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List papers, optionally filtered by status ('pending' maps to 'pending_approval')."""
    stmt = select(Paper).order_by(Paper.created_at.desc())
    if status_filter is not None and status_filter.strip():
        normalized = status_filter.strip().lower()
        if normalized == "pending":
            mapped = PaperStatus.PENDING_APPROVAL
        else:
            try:
                mapped = PaperStatus(normalized)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Invalid paper status filter: {status_filter}",
                ) from exc
        stmt = stmt.where(Paper.status == mapped)

    papers = db.scalars(stmt).all()
    return [
        {
            "id": str(p.id),
            "title": p.title,
            "status": p.status.value,
            "class_name": p.class_name,
            "subject": p.subject,
            "created_at": p.created_at.isoformat(),
            "rejected_at": p.rejected_at.isoformat() if p.rejected_at else None,
            "rejection_feedback": p.rejection_feedback,
        }
        for p in papers
    ]


@export_router.post("/blueprint", status_code=status.HTTP_201_CREATED)
def create_blueprint(
    payload: BlueprintRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Build a multi-set exam paper blueprint from approved questions using PuLP CBC (or greedy fallback)."""
    course = db.get(Course, payload.course_id) if payload.course_id is not None else None
    if payload.course_id is not None and course is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found")
    school_class = db.get(SchoolClass, payload.class_id) if payload.class_id is not None else None
    if payload.class_id is not None and school_class is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Class not found")
    division = db.get(Division, payload.division_id) if payload.division_id is not None else None
    if payload.division_id is not None and division is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Division not found")

    cleaned_year: str | None = None
    if payload.year_level is not None and payload.year_level.strip():
        cleaned_year = payload.year_level.strip().upper()
        if cleaned_year not in _YEAR_LEVELS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="year_level must be one of FY, SY, TY.",
            )

    resolved_class = payload.class_name.strip() or (school_class.name if school_class else "General")
    resolved_subject = payload.subject.strip() or (course.name if course else "General")

    selected_unit_ids: list[uuid.UUID] | None = None
    if payload.unit_percentages is not None:
        selected_unit_ids = list(payload.unit_percentages.keys())
    elif payload.unit_ids:
        selected_unit_ids = list(dict.fromkeys(payload.unit_ids))
    elif payload.unit_numbers:
        clean_nums = [n.strip() for n in payload.unit_numbers if n and n.strip()]
        if clean_nums:
            unit_stmt = select(SyllabusUnit.id).where(SyllabusUnit.unit_title.in_(clean_nums))
            if payload.class_id is not None and school_class is not None:
                unit_stmt = unit_stmt.where(func.lower(SyllabusUnit.class_name) == school_class.name.lower())
            elif payload.course_id is not None and course is not None:
                course_class_names = [course.name.lower()]
                if cleaned_year:
                    course_class_names.append(f"{course.name} ({cleaned_year})".lower())
                unit_stmt = unit_stmt.where(func.lower(SyllabusUnit.class_name).in_(course_class_names))
            matched_ids = db.scalars(unit_stmt).all()
            if not matched_ids:
                # Fall back to matching unit number across any syllabus unit when subject/class strings differ
                matched_ids = db.scalars(
                    select(SyllabusUnit.id).where(SyllabusUnit.unit_title.in_(clean_nums))
                ).all()
            selected_unit_ids = list(dict.fromkeys(matched_ids))

    stmt = (
        select(Question)
        .join(SyllabusUnit, Question.unit_id == SyllabusUnit.id)
        .where(Question.status == QuestionStatus.APPROVED)
    )
    if selected_unit_ids is not None:
        stmt = stmt.where(Question.unit_id.in_(selected_unit_ids))
    else:
        stmt = stmt.where(
            func.lower(SyllabusUnit.class_name) == resolved_class.lower(),
            func.lower(SyllabusUnit.subject) == resolved_subject.lower(),
        )

    candidates = db.scalars(stmt.order_by(Question.created_at.asc())).all()

    target_unit_ids = (
        set(selected_unit_ids)
        if selected_unit_ids is not None
        else {q.unit_id for q in candidates}
    )
    diff_targets = {
        "easy": payload.difficulty.easy,
        "medium": payload.difficulty.medium,
        "hard": payload.difficulty.hard,
    }

    try:
        solved = solve_paper_blueprint(
            candidates,
            total_marks=payload.total_marks,
            num_sets=payload.sets,
            difficulty_targets=diff_targets,
            target_unit_ids=target_unit_ids,
        )
    except InsufficientCandidatesError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "Insufficient approved candidate questions to satisfy blueprint.",
                "missing_marks": exc.missing_marks,
                "missing_difficulty": exc.missing_difficulty,
            },
        ) from exc

    paper = Paper(
        created_by=current_user.id,
        title=payload.title.strip(),
        class_name=resolved_class,
        subject=resolved_subject,
        total_marks=payload.total_marks,
        sets=payload.sets,
        difficulty_easy_pct=payload.difficulty.easy,
        difficulty_medium_pct=payload.difficulty.medium,
        difficulty_hard_pct=payload.difficulty.hard,
        status=PaperStatus.DRAFT,
        course_id=payload.course_id,
        year_level=cleaned_year,
        class_id=payload.class_id,
        division_id=payload.division_id,
        quality_card=solved.quality_card,
    )
    db.add(paper)
    db.flush()

    sets_response: dict[str, list[dict]] = {}
    for set_label, q_list in solved.sets.items():
        sets_response[set_label] = []
        for pos, q in enumerate(q_list, start=1):
            db.add(
                PaperItem(
                    paper_id=paper.id,
                    set_label=set_label,
                    position=pos,
                    question_id=q.id,
                    marks=q.marks,
                )
            )
            sets_response[set_label].append(
                {
                    "position": pos,
                    "question_id": str(q.id),
                    "marks": q.marks,
                    "difficulty": q.difficulty.value,
                    "unit_id": str(q.unit_id),
                }
            )

    write_audit_log(
        db,
        actor_id=current_user.id,
        action="paper_blueprint_created",
        target=f"paper:{paper.id}",
        details={"method": solved.method, "sets": payload.sets, "total_marks": payload.total_marks},
    )
    db.commit()

    return {
        "paper_id": str(paper.id),
        "title": paper.title,
        "status": paper.status.value,
        "method": solved.method,
        "per_set_totals": solved.per_set_totals,
        "sets": sets_response,
        "quality_card": solved.quality_card,
    }


@export_router.post("/{paper_id}/export")
def export_draft_paper(
    paper_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Render watermarked draft PDF and record SHA-256 + HMAC (keeps status as 'draft' until escalated)."""
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")
    if paper.status != PaperStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Paper status is '{paper.status.value}'; draft export requires 'draft'.",
        )

    institution_name, sets_items = _load_paper_render_payload(db, paper)
    pdf_bytes = render_paper_pdf(
        institution_name=institution_name,
        paper_title=paper.title,
        class_name=paper.class_name,
        subject=paper.subject,
        total_marks=paper.total_marks,
        sets_items=sets_items,
        is_draft=True,
    )
    sha256_hex = compute_sha256(pdf_bytes)
    hmac_sig = compute_hmac(sha256_hex)
    export_file_name = f"{_safe_slug(paper.title)}_draft.pdf"

    existing_draft = db.scalar(
        select(ExportedPaperHash).where(
            ExportedPaperHash.paper_id == paper.id,
            ExportedPaperHash.export_type == PaperExportType.DRAFT,
        )
    )
    if existing_draft is None:
        db.add(
            ExportedPaperHash(
                paper_id=paper.id,
                export_type=PaperExportType.DRAFT,
                sha256=sha256_hex,
                hmac_signature=hmac_sig,
                export_file_name=export_file_name,
                is_final=False,
                approver_id=None,
            )
        )
        write_audit_log(
            db,
            actor_id=current_user.id,
            action="paper_exported_draft",
            target=f"paper:{paper.id}",
            details={"sha256": sha256_hex, "file_name": export_file_name},
        )
        db.commit()
    else:
        sha256_hex = existing_draft.sha256
        hmac_sig = existing_draft.hmac_signature
        export_file_name = existing_draft.export_file_name or export_file_name

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{export_file_name}"',
            "X-Paper-SHA256": sha256_hex,
            "X-Paper-HMAC": hmac_sig,
        },
    )


@export_router.get("/{paper_id}/draft")
def download_draft_paper(
    paper_id: uuid.UUID,
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Download the watermarked draft PDF for an already-exported paper in any status."""
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")
    draft_row = db.scalar(
        select(ExportedPaperHash).where(
            ExportedPaperHash.paper_id == paper.id,
            ExportedPaperHash.export_type == PaperExportType.DRAFT,
        )
    )
    if draft_row is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Download the draft first.")

    institution_name, sets_items = _load_paper_render_payload(db, paper)
    pdf_bytes = render_paper_pdf(
        institution_name=institution_name,
        paper_title=paper.title,
        class_name=paper.class_name,
        subject=paper.subject,
        total_marks=paper.total_marks,
        sets_items=sets_items,
        is_draft=True,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{draft_row.export_file_name or _safe_slug(paper.title) + "_draft.pdf"}"',
            "X-Paper-SHA256": draft_row.sha256,
            "X-Paper-HMAC": draft_row.hmac_signature,
        },
    )


@export_router.post("/{paper_id}/escalate")
def escalate_paper(
    paper_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Send an exported draft paper to the Super Admin approval desk (409 if not exported yet)."""
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")

    draft_row = db.scalar(
        select(ExportedPaperHash).where(
            ExportedPaperHash.paper_id == paper.id,
            ExportedPaperHash.export_type == PaperExportType.DRAFT,
        )
    )
    if draft_row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Draft must be downloaded before escalating to the Super Admin desk.",
        )

    if paper.status != PaperStatus.DRAFT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Paper status is '{paper.status.value}'; escalate requires 'draft'.",
        )

    now = datetime.now(timezone.utc)
    paper.status = PaperStatus.PENDING_APPROVAL
    paper.escalated_by = current_user.id
    paper.escalated_at = now

    write_audit_log(
        db,
        actor_id=current_user.id,
        action="paper_escalated",
        target=f"paper:{paper.id}",
        details={"title": paper.title},
    )
    db.commit()

    sent = send_plain_email(
        subject=f"[Sahayak] Paper escalated for approval: {paper.title}",
        body=(
            f"Paper '{paper.title}' ({paper.class_name} - {paper.subject}) was escalated "
            f"by {current_user.username} at {now.isoformat()}."
        ),
    )
    return {
        "paper_id": str(paper.id),
        "status": paper.status.value,
        "escalated_by": str(paper.escalated_by),
        "escalated_at": paper.escalated_at.isoformat(),
        "email_status": "email_sent" if sent else "email_not_sent",
    }


@export_router.get("/{paper_id}/hashes")
def get_paper_hashes(
    paper_id: uuid.UUID,
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return stored SHA-256 and HMAC metadata for a paper's draft/final exports."""
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")

    rows = db.scalars(
        select(ExportedPaperHash)
        .where(ExportedPaperHash.paper_id == paper.id)
        .order_by(ExportedPaperHash.created_at.asc())
    ).all()
    return [
        {
            "id": str(r.id),
            "paper_id": str(r.paper_id),
            "export_type": r.export_type.value,
            "sha256": r.sha256,
            "hmac_signature": r.hmac_signature,
            "export_file_name": r.export_file_name,
            "is_final": r.is_final,
            "approver_id": str(r.approver_id) if r.approver_id else None,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@export_router.post("/{paper_id}/approve")
def approve_paper(
    paper_id: uuid.UUID,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Super Admin approval gate: renders clean final PDF, stores final hash + HMAC, marks approved."""
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")
    if paper.status != PaperStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Paper status is '{paper.status.value}'; approval requires 'pending_approval'.",
        )

    institution_name, sets_items = _load_paper_render_payload(db, paper)
    final_pdf_bytes = render_paper_pdf(
        institution_name=institution_name,
        paper_title=paper.title,
        class_name=paper.class_name,
        subject=paper.subject,
        total_marks=paper.total_marks,
        sets_items=sets_items,
        is_draft=False,
    )
    sha256_hex = compute_sha256(final_pdf_bytes)
    hmac_sig = compute_hmac(sha256_hex)
    export_file_name = f"{_safe_slug(paper.title)}_final.pdf"
    now = datetime.now(timezone.utc)

    db.add(
        ExportedPaperHash(
            paper_id=paper.id,
            export_type=PaperExportType.FINAL,
            sha256=sha256_hex,
            hmac_signature=hmac_sig,
            export_file_name=export_file_name,
            is_final=True,
            approver_id=current_user.id,
        )
    )
    paper.status = PaperStatus.APPROVED
    paper.approved_by = current_user.id
    paper.approved_at = now

    write_audit_log(
        db,
        actor_id=current_user.id,
        action="paper_approved",
        target=f"paper:{paper.id}",
        details={"sha256": sha256_hex, "file_name": export_file_name},
    )
    db.commit()

    return {
        "paper_id": str(paper.id),
        "status": paper.status.value,
        "export_type": PaperExportType.FINAL.value,
        "sha256": sha256_hex,
        "hmac_signature": hmac_sig,
        "export_file_name": export_file_name,
        "is_final": True,
        "approved_by": str(paper.approved_by),
        "approved_at": paper.approved_at.isoformat(),
    }


@export_router.post("/{paper_id}/reject")
def reject_paper(
    paper_id: uuid.UUID,
    payload: RejectPaperRequest,
    current_user: User = Depends(require_super_admin),
    db: Session = Depends(get_db),
):
    """Super Admin rejection gate: requires pending_approval, checks injection guard, records feedback."""
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")
    if paper.status != PaperStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Paper status is '{paper.status.value}'; reject requires 'pending_approval'.",
        )

    try:
        guard_text(
            payload.feedback,
            source_id=f"reject:{paper.id}",
            db=db,
            actor_id=current_user.id,
        )
    except GuardBlocked as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Feedback contains blocked prompt-injection instructions.",
        ) from exc

    now = datetime.now(timezone.utc)
    paper.status = PaperStatus.REJECTED
    paper.rejected_by = current_user.id
    paper.rejected_at = now
    paper.rejection_feedback = payload.feedback

    write_audit_log(
        db,
        actor_id=current_user.id,
        action="paper_rejected",
        target=f"paper:{paper.id}",
        details={"paper_id": str(paper.id), "feedback_length": len(payload.feedback)},
    )
    db.commit()

    return {
        "paper_id": str(paper.id),
        "status": paper.status.value,
        "rejected_by": str(paper.rejected_by),
        "rejected_at": paper.rejected_at.isoformat(),
        "rejection_feedback": paper.rejection_feedback,
    }


@export_router.get("/{paper_id}/final")
def download_final_paper(
    paper_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Regenerate final PDF from DB, verify hash matches stored final hash, or alert tamper_suspected."""
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found")
    if paper.status != PaperStatus.APPROVED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Final PDF is available only for approved papers.",
        )

    final_row = db.scalar(
        select(ExportedPaperHash).where(
            ExportedPaperHash.paper_id == paper.id,
            ExportedPaperHash.export_type == PaperExportType.FINAL,
        )
    )
    if final_row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Final hash record missing")

    institution_name, sets_items = _load_paper_render_payload(db, paper)
    regen_bytes = render_paper_pdf(
        institution_name=institution_name,
        paper_title=paper.title,
        class_name=paper.class_name,
        subject=paper.subject,
        total_marks=paper.total_marks,
        sets_items=sets_items,
        is_draft=False,
    )
    regen_sha256 = compute_sha256(regen_bytes)

    hash_matches = hmac.compare_digest(regen_sha256, final_row.sha256)
    sig_matches = verify_hmac(final_row.sha256, final_row.hmac_signature)
    if not (hash_matches and sig_matches):
        record_alert(
            db,
            SecurityAlertType.TAMPER_SUSPECTED,
            f"paper:{paper.id}",
            reason="final_hash_mismatch",
        )
        write_audit_log(
            db,
            actor_id=current_user.id,
            action="paper_tamper_suspected",
            target=f"paper:{paper.id}",
            details={"expected_sha256": final_row.sha256, "regenerated_sha256": regen_sha256},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Final paper integrity verification failed (tamper suspected).",
        )

    return Response(
        content=regen_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{final_row.export_file_name}"',
            "X-Paper-SHA256": regen_sha256,
        },
    )


@export_router.post("/verify")
async def verify_paper_file(
    file: UploadFile | None = File(default=None),
    sha256: str | None = Form(default=None),
    _current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Verify an uploaded PDF or pasted SHA-256 hash against exported_paper_hashes and PAPER_HMAC_KEY."""
    if file is not None:
        raw_bytes = await file.read()
        sha256_hex = compute_sha256(raw_bytes)
    elif sha256 is not None and sha256.strip():
        sha256_hex = sha256.strip().lower()
    else:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide either a PDF file or a SHA-256 hash.",
        )

    hash_row = db.scalar(
        select(ExportedPaperHash).where(ExportedPaperHash.sha256 == sha256_hex).limit(1)
    )
    if hash_row is None:
        return {
            "match": "none",
            "paper_id": None,
            "hmac_valid": False,
            "approved_by": None,
            "approved_at": None,
        }

    hmac_valid = verify_hmac(sha256_hex, hash_row.hmac_signature)
    paper = db.get(Paper, hash_row.paper_id)
    return {
        "match": hash_row.export_type.value,
        "paper_id": str(hash_row.paper_id),
        "hmac_valid": hmac_valid,
        "approved_by": str(paper.approved_by) if paper and paper.approved_by else None,
        "approved_at": paper.approved_at.isoformat() if paper and paper.approved_at else None,
    }


@overview_router.get("/papers")
def list_overview_papers(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Admin sees their own papers; Super Admin sees all papers with reference labels & export flags."""
    stmt = select(Paper).order_by(Paper.created_at.desc())
    if current_user.role != UserRole.SUPER_ADMIN:
        stmt = stmt.where(Paper.created_by == current_user.id)
    papers = db.scalars(stmt).all()

    courses_map = {c.id: c.name for c in db.scalars(select(Course)).all()}
    classes_map = {c.id: c.name for c in db.scalars(select(SchoolClass)).all()}
    divs_map = {d.id: d.name for d in db.scalars(select(Division)).all()}
    users_map = {u.id: (u.full_name or u.username) for u in db.scalars(select(User)).all()}

    paper_ids = [p.id for p in papers]
    hash_rows = (
        db.scalars(select(ExportedPaperHash).where(ExportedPaperHash.paper_id.in_(paper_ids))).all()
        if paper_ids
        else []
    )
    export_types_by_paper: dict[uuid.UUID, set[str]] = {}
    for hr in hash_rows:
        export_types_by_paper.setdefault(hr.paper_id, set()).add(hr.export_type.value)

    return [
        {
            "id": str(p.id),
            "title": p.title,
            "status": p.status.value,
            "class_name": p.class_name,
            "subject": p.subject,
            "course_id": p.course_id,
            "course_name": courses_map.get(p.course_id) if p.course_id else p.subject,
            "year_level": p.year_level or "",
            "class_id": p.class_id,
            "school_class_name": classes_map.get(p.class_id) if p.class_id else p.class_name,
            "division_id": p.division_id,
            "division_name": divs_map.get(p.division_id) if p.division_id else "",
            "total_marks": p.total_marks,
            "sets": p.sets,
            "created_by": str(p.created_by),
            "created_by_name": users_map.get(p.created_by, ""),
            "created_at": p.created_at.isoformat(),
            "escalated_at": p.escalated_at.isoformat() if p.escalated_at else None,
            "approved_at": p.approved_at.isoformat() if p.approved_at else None,
            "rejected_at": p.rejected_at.isoformat() if p.rejected_at else None,
            "rejection_feedback": p.rejection_feedback,
            "has_draft_export": "draft" in export_types_by_paper.get(p.id, set()),
            "has_final_export": "final" in export_types_by_paper.get(p.id, set()),
            "quality_card": p.quality_card,
        }
        for p in papers
    ]
