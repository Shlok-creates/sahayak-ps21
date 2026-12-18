"""Two-tier Parent-Document Retrieval (PDR), Map-Reduce budgeting, and grounded RAG."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import logging
import os
import re
import time
from typing import Iterator, Literal
import uuid

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    AskLog,
    AskSource,
    Chunk,
    ParentSection,
    Question,
    QuestionDifficulty,
    QuestionStatus,
    SyllabusUnit,
    Upload,
    UploadKind,
    UploadStatus,
)
from app.pipeline.harness import (
    HarnessBudget,
    _extract_json_dict,
    _log_prompt_hash,
    _redact_obj,
    call_provider_with_fallback,
    redact_secrets,
    resolve_model_name,
    run_harness_task,
    stream_provider_with_fallback,
    translate_answer_from_english,
    translate_query_to_english,
)
from app.pipeline.nlp import detect_language, embed_texts
from app.pipeline.repeat_guard import compute_text_sha256
from app.pipeline.tagging import infer_bloom_rule, score_difficulty_rule


logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_HEX_HASH_RE = re.compile(r"\b[0-9a-fA-F]{24,}\b")
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"'`<>|)\]]+")
_UNIX_PATH_RE = re.compile(r"(?:(?<=^)|(?<=[\s(\"'`]))/(?:[\w.\-]+/)+[\w.\-]+")
_INTERNAL_KV_RE = re.compile(
    r"(?i)\b(?:question_id|document_id|chunk_id|parent_section_id|parent_id|unit_id|paper_id|upload_id|user_id|actor_id|source_hash|hmac_signature|text_sha256|file_sha256|prompt_sha256)\b(?:\s*[:=]\s*[^\s,;)\]]*)?"
)
_HASH_TOKEN_RE = re.compile(r"(?i)\b(?:sha-?256|sha|hash)\b(?:\s*[:=]\s*[^\s,;)\]]*)?")
_SOURCE_META_RE = re.compile(
    r"(?i)(?:\[\s*source[^\]]*\]|\bsource\s*[:=]\s*[^\n,;)\]]+)"
)
_SUSPECT_TAIL_RE = re.compile(
    r"(?i)(?:[0-9a-f-]{8,}|(?:question|document|chunk|parent|unit|paper|upload|user|actor|source|sha|hash)[a-z0-9_-]*|[a-z]:\\.*|/[\w./-]+)$"
)

_TEACHER_ANSWER_STYLE = (
    "You are Sahayak, a helpful exam assistant for school teachers and administrators.\n"
    "Write in plain, simple language with short sentences. Avoid technical jargon, code, SQL, or database terms.\n"
    "Format your answer cleanly in Markdown using short headings (##), bullet points, or numbered steps.\n"
    "When comparing items or when the question asks for a table (such as marks by unit or key topics), ALWAYS include a valid Markdown table using | col | col | and | --- | --- |.\n"
    "You may use one emoji sparingly at the start of a heading if helpful.\n"
    "STRICT PRIVACY RULES:\n"
    "- Answer ONLY from the provided context. If the answer is not in the context, state that clearly.\n"
    "- NEVER include document IDs, question IDs, UUIDs, hashes, file paths, or labels like question_id, source, sha, or hash.\n"
    "- Do NOT add raw citation tags or file paths inside your answer prose; citations are displayed separately."
)


def _strip_unsafe_only(text: str) -> str:
    """Strip secrets, UUIDs, hashes, internal labels, and file paths without trimming whitespace."""
    cleaned = redact_secrets(text or "")
    cleaned = _SOURCE_META_RE.sub("", cleaned)
    cleaned = _UUID_RE.sub("", cleaned)
    cleaned = _HEX_HASH_RE.sub("", cleaned)
    cleaned = _WIN_PATH_RE.sub("", cleaned)
    cleaned = _UNIX_PATH_RE.sub("", cleaned)
    cleaned = _INTERNAL_KV_RE.sub("", cleaned)
    cleaned = _HASH_TOKEN_RE.sub("", cleaned)
    return cleaned


def sanitize_user_answer(text: str) -> str:
    """Strip secrets, UUIDs, hashes, internal field names, and file paths from user-facing answers."""
    cleaned = _strip_unsafe_only(text)
    # Clean residual empty brackets/parens or extra horizontal whitespace without collapsing Markdown structure
    cleaned = re.sub(r"\(\s*\)|\[\s*\]", "", cleaned)
    lines = [re.sub(r"[ \t]{2,}", " ", ln).rstrip() for ln in cleaned.splitlines()]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _display_file_name(raw_name: str) -> str:
    base = os.path.basename((raw_name or "").replace("\\", "/")).strip()
    base = _UUID_RE.sub("", base)
    base = _HEX_HASH_RE.sub("", base).strip(" _-")
    return base or "Course material"


def _clean_display_citations(citations: list[dict | CitationItem]) -> list[dict]:
    """Normalize citations to display-only file basename and unit name without IDs or paths."""
    cleaned: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in citations:
        raw_file = item.file if isinstance(item, CitationItem) else str(item.get("file", ""))
        raw_unit = item.unit if isinstance(item, CitationItem) else str(item.get("unit", ""))
        disp_file = _display_file_name(raw_file)
        disp_unit = sanitize_user_answer(raw_unit) or "General"
        key = (disp_file, disp_unit)
        if key not in seen:
            seen.add(key)
            cleaned.append({"file": disp_file, "unit": disp_unit})
    return cleaned


def _prepare_rag_context(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    include_drafts: bool,
    guard_ms: float = 0.0,
) -> dict:
    """Run stages a–f (language detect, query translation, embedding, repeat guard, top-5 PDR, map-reduce)."""
    settings = get_settings()
    budget = HarnessBudget(max_calls=8)
    warnings: list[str] = []

    # a. Language detection & query translation (non-English only)
    t_detect = time.perf_counter()
    detected_language = detect_language(query)
    detect_ms = round((time.perf_counter() - t_detect) * 1000, 1)

    t_trans_q = time.perf_counter()
    query_english, q_warnings = translate_query_to_english(
        db=db,
        query=query,
        detected_language=detected_language,
        budget=budget,
    )
    translate_query_ms = round((time.perf_counter() - t_trans_q) * 1000, 1)
    warnings.extend(q_warnings)

    # b. Embed English query
    t_embed = time.perf_counter()
    query_embedding = embed_texts([query_english])[0]
    embed_ms = round((time.perf_counter() - t_embed) * 1000, 1)

    # b2. Repeat Guard check + c/d/e/f Vector Search & PDR (limited to top 5 passages)
    t_vec = time.perf_counter()
    q_dist_expr = Question.embedding.cosine_distance(query_embedding)
    nearest_q = db.execute(
        select(Question, q_dist_expr.label("distance"))
        .where(
            Question.status == QuestionStatus.APPROVED,
            Question.embedding.is_not(None),
        )
        .order_by(q_dist_expr.asc())
        .limit(1)
    ).first()

    if nearest_q is not None and (1.0 - float(nearest_q.distance)) >= 0.85:
        matched_q = nearest_q.Question
        citations = _clean_display_citations(
            [{"file": matched_q.source_file, "unit": matched_q.source_unit}]
        )
        clean_q = sanitize_user_answer(matched_q.question_text)
        vector_search_ms = round((time.perf_counter() - t_vec) * 1000, 1)
        return {
            "mode": "repeat_hit",
            "budget": budget,
            "warnings": warnings,
            "detected_language": detected_language,
            "query_english": query_english,
            "query_embedding": query_embedding,
            "source": AskSource.BANK,
            "question_id_str": None,
            "citations": citations,
            "english_answer": f'This question already exists in the question bank.\n\n> {clean_q}',
            "map_reduce_used": False,
            "packed_context": "",
            "ordered_parents": [],
            "preferred_unit_id": None,
            "timings": {
                "guard_ms": round(guard_ms, 1),
                "detect_ms": detect_ms,
                "translate_query_ms": translate_query_ms,
                "embed_ms": embed_ms,
                "vector_search_ms": vector_search_ms,
            },
        }

    # c. Child retrieval (capped at top 5 matching passages)
    top_k = min(max(1, settings.top_n_chunks), 5)
    dist_expr = Chunk.embedding.cosine_distance(query_embedding)
    stmt = (
        select(Chunk, ParentSection, Upload, SyllabusUnit, Question, dist_expr.label("distance"))
        .join(ParentSection, Chunk.parent_section_id == ParentSection.id)
        .join(Upload, ParentSection.upload_id == Upload.id)
        .join(SyllabusUnit, ParentSection.unit_id == SyllabusUnit.id)
        .outerjoin(Question, Chunk.question_id == Question.id)
        .where(Chunk.embedding.is_not(None))
    )
    if not include_drafts:
        stmt = stmt.where(
            or_(Chunk.question_id.is_(None), Question.status == QuestionStatus.APPROVED)
        )
    else:
        warnings.append("draft_chunks_included")

    hits = db.execute(stmt.order_by(dist_expr.asc()).limit(top_k)).all()

    # d. Parent resolution (deduplicate parents in rank order, capped at top 5)
    parents_by_id: dict[uuid.UUID, RetrievedParent] = {}
    ordered_parents: list[RetrievedParent] = []
    best_similarity = 0.0
    preferred_unit_id: uuid.UUID | None = None
    top_draft_question_id: uuid.UUID | None = None

    for chunk, parent, upload, unit, question, distance in hits:
        similarity = max(0.0, 1.0 - float(distance))
        if similarity > best_similarity:
            best_similarity = similarity
            preferred_unit_id = unit.id
            if question is not None and question.status == QuestionStatus.DRAFT:
                top_draft_question_id = question.id
            else:
                top_draft_question_id = None

        if parent.id not in parents_by_id:
            rp = RetrievedParent(
                parent_id=parent.id,
                unit_id=unit.id,
                title=parent.title,
                text=parent.text,
                token_estimate=parent.token_estimate,
                file_name=upload.file_name,
                unit_title=unit.unit_title,
                best_similarity=similarity,
            )
            parents_by_id[parent.id] = rp
            ordered_parents.append(rp)

    ordered_parents = ordered_parents[:5]

    # e & f. Context budget & Map-Reduce
    packed_context, map_reduce_used = _pack_context_with_optional_map_reduce(
        db=db,
        parents=ordered_parents,
        budget=budget,
    )
    vector_search_ms = round((time.perf_counter() - t_vec) * 1000, 1)

    is_bank_hit = best_similarity >= 0.65 and bool(packed_context)
    source = (
        (AskSource.DRAFT if top_draft_question_id is not None else AskSource.BANK)
        if is_bank_hit
        else AskSource.DRAFT
    )
    question_id_str = (
        str(top_draft_question_id) if (is_bank_hit and top_draft_question_id is not None) else None
    )
    citations = _clean_display_citations(
        [{"file": p.file_name, "unit": p.unit_title} for p in ordered_parents[:3]]
    )

    return {
        "mode": "bank_hit" if is_bank_hit else "draft_create",
        "budget": budget,
        "warnings": warnings,
        "detected_language": detected_language,
        "query_english": query_english,
        "query_embedding": query_embedding,
        "source": source,
        "question_id_str": question_id_str,
        "citations": citations,
        "english_answer": "",
        "map_reduce_used": map_reduce_used,
        "packed_context": packed_context,
        "ordered_parents": ordered_parents,
        "preferred_unit_id": preferred_unit_id,
        "timings": {
            "guard_ms": round(guard_ms, 1),
            "detect_ms": detect_ms,
            "translate_query_ms": translate_query_ms,
            "embed_ms": embed_ms,
            "vector_search_ms": vector_search_ms,
        },
    }


def _build_bank_rule_answer(ordered_parents: list[RetrievedParent]) -> str:
    """Plain teacher-friendly fallback answer without internal jargon or IDs."""
    lead = ordered_parents[0]
    snippet = sanitize_user_answer(lead.text)
    unit_name = sanitize_user_answer(lead.unit_title) or "Course unit"
    return f"### Key points from {unit_name}\n\n{snippet}"


@dataclass
class RetrievedParent:
    """Deduplicated PDR parent section with its upload file and syllabus unit metadata."""

    parent_id: uuid.UUID
    unit_id: uuid.UUID
    title: str
    text: str
    token_estimate: int
    file_name: str
    unit_title: str
    best_similarity: float


class CitationItem(BaseModel):
    file: str
    unit: str


class GroundedAnswerSchema(BaseModel):
    answer: str
    citations: list[CitationItem] = Field(default_factory=list)


class MapSummarySchema(BaseModel):
    summary: str


class DraftQuestionSchema(BaseModel):
    question_text: str
    answer: str
    marks: int = Field(default=5, ge=1, le=20)
    bloom_level: Literal["remember", "understand", "apply", "analyze", "evaluate", "create"] = "understand"
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    difficulty_reason: str = Field(default="Rule: drafted question default", max_length=159)


def _rule_summarize_parent(parent: RetrievedParent) -> str:
    """Extractive fallback summary preserving lines containing numbers, dates, fees, or conditions."""
    lines = [ln.strip() for ln in parent.text.splitlines() if ln.strip()]
    if len(parent.text) <= 400 or len(lines) <= 4:
        return f"[{parent.file_name} | {parent.unit_title}] {parent.text}"
    kept = [ln for ln in lines if any(ch.isdigit() for ch in ln)]
    if not kept:
        kept = lines[:4]
    return f"[{parent.file_name} | {parent.unit_title}] " + "\n".join(kept[:8])


def _map_single_parent(
    parent: RetrievedParent,
    *,
    use_llm: bool,
    model_name: str,
) -> tuple[str, str | None, str | None]:
    """Summarize one parent section (called in parallel worker threads)."""
    if not use_llm:
        return _rule_summarize_parent(parent), None, None

    prompt = (
        'Task: map_summarize_parent\n'
        'Output JSON Schema: {"summary": "string"}\n'
        "Summarize this section while keeping EVERY number, date, fee amount, and condition intact.\n"
        f"Section ({parent.file_name} | {parent.unit_title}):\n{parent.text[:3000]}"
    )
    try:
        raw, key_label = call_provider_with_fallback(prompt, model_name)
        parsed = _extract_json_dict(raw)
        validated = MapSummarySchema.model_validate(_redact_obj(parsed))
        return f"[{parent.file_name} | {parent.unit_title}] {validated.summary}", prompt, key_label
    except Exception:
        return _rule_summarize_parent(parent), prompt, None


def _pack_context_with_optional_map_reduce(
    *,
    db: Session,
    parents: list[RetrievedParent],
    budget: HarnessBudget,
) -> tuple[str, bool]:
    """Pack deduplicated parent sections under budget; run parallel Map-Reduce if enabled & over budget."""
    settings = get_settings()
    budget_tokens = max(1, int(settings.context_budget_ratio * settings.max_context_tokens))
    total_tokens = sum(max(1, len(p.text) // 4) for p in parents)

    if settings.map_reduce_enabled and total_tokens > budget_tokens and parents:
        has_key = bool(settings.primary_llm_api_key)
        model_name = resolve_model_name()

        eligible_parents: list[tuple[RetrievedParent, bool]] = []
        for p in parents:
            if has_key and budget.try_consume():
                eligible_parents.append((p, True))
            else:
                eligible_parents.append((p, False))

        summaries: list[str] = []
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(
                executor.map(
                    lambda item: _map_single_parent(
                        item[0],
                        use_llm=item[1],
                        model_name=model_name,
                    ),
                    eligible_parents,
                )
            )

        for summary_text, prompt_used, key_label in results:
            if prompt_used is not None:
                _log_prompt_hash(db, model_name, prompt_used)
            if key_label is not None:
                budget.key_labels_used.append(key_label)
            summaries.append(redact_secrets(summary_text))

        # Reduce step: merge summaries into one context block
        merged = "\n\n".join(summaries)
        max_chars = budget_tokens * 4
        if len(merged) > max_chars:
            merged = merged[:max_chars]
        return merged, True

    # Pack parents in rank order until budget is reached
    packed_parts: list[str] = []
    used_tokens = 0
    for p in parents:
        est = max(1, len(p.text) // 4)
        if packed_parts and used_tokens + est > budget_tokens:
            break
        packed_parts.append(f"[Source: {p.file_name} | Unit: {p.unit_title}]\n{p.text}")
        used_tokens += est
    return "\n\n".join(packed_parts), False


def _create_draft_question_and_chunk(
    *,
    db: Session,
    user_id: uuid.UUID,
    query_english: str,
    query_embedding: list[float],
    preferred_unit_id: uuid.UUID | None,
    budget: HarnessBudget,
) -> tuple[uuid.UUID | None, str, list[dict]]:
    """Draft a new question via harness/rules and store as draft + indexed chunk."""
    unit = None
    if preferred_unit_id is not None:
        unit = db.get(SyllabusUnit, preferred_unit_id)
    if unit is None:
        unit = db.scalar(select(SyllabusUnit).order_by(SyllabusUnit.created_at.asc()).limit(1))

    rule_bloom = infer_bloom_rule(query_english)
    rule_diff, rule_reason = score_difficulty_rule(5, rule_bloom)

    def _fallback() -> dict:
        return {
            "question_text": query_english,
            "answer": (
                "No closely matching approved material was found yet.\n\n"
                f"**Draft question for review:** {query_english}"
            ),
            "marks": 5,
            "bloom_level": rule_bloom,
            "difficulty": rule_diff.value,
            "difficulty_reason": rule_reason[:159],
        }

    drafted, _ = run_harness_task(
        db=db,
        task_name="draft_new_question",
        prompt_input=(
            "Write a clear school exam question and a short teacher-friendly Markdown draft answer "
            "(plain language, short headings, bullets or steps, and a valid Markdown table using | col | col | and | --- | --- | "
            "whenever the prompt asks for a table or comparison; no code, no IDs, hashes, or file paths) for: "
            f"{query_english}"
        ),
        schema_model=DraftQuestionSchema,
        rule_fallback=_fallback,
        budget=budget,
    )

    if unit is None:
        return None, redact_secrets(drafted.answer), []

    # Find or create a ParentSection in this unit to attach the draft chunk
    parent_section = db.scalar(
        select(ParentSection)
        .where(ParentSection.unit_id == unit.id)
        .order_by(ParentSection.created_at.desc())
        .limit(1)
    )
    if parent_section is None:
        upload = Upload(
            uploaded_by=user_id,
            kind=UploadKind.QUESTION_BANK,
            file_name="draft_generated",
            file_sha256=hashlib.sha256(query_english.encode("utf-8")).hexdigest(),
            class_name=unit.class_name,
            subject=unit.subject,
            unit_title=unit.unit_title,
            row_count=1,
            status=UploadStatus.PARSED,
        )
        db.add(upload)
        db.flush()

        parent_section = ParentSection(
            unit_id=unit.id,
            upload_id=upload.id,
            title=unit.unit_title,
            text=drafted.question_text,
            token_estimate=max(1, len(drafted.question_text) // 4),
        )
        db.add(parent_section)
        db.flush()

    q_text = redact_secrets(drafted.question_text.strip() or query_english)
    new_question = Question(
        unit_id=unit.id,
        question_text=q_text,
        marks=drafted.marks,
        bloom_level=drafted.bloom_level,
        difficulty=QuestionDifficulty(drafted.difficulty),
        difficulty_reason=redact_secrets(drafted.difficulty_reason)[:159],
        source_file="draft_generated",
        source_unit=unit.unit_title,
        text_sha256=compute_text_sha256(q_text),
        embedding=query_embedding,
        status=QuestionStatus.DRAFT,
        created_by=user_id,
        language="en",
    )
    db.add(new_question)
    db.flush()

    new_chunk = Chunk(
        parent_section_id=parent_section.id,
        question_id=new_question.id,
        text=q_text,
        language="en",
        embedding=query_embedding,
    )
    db.add(new_chunk)
    db.flush()

    citations = _clean_display_citations([{"file": unit.unit_title, "unit": unit.unit_title}])
    return new_question.id, sanitize_user_answer(drafted.answer), citations


def answer_query_with_rag(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    include_drafts: bool = False,
    guard_ms: float = 0.0,
) -> dict:
    """Execute full multilingual PDR + Map-Reduce + grounded RAG pipeline and log to ask_log."""
    started = time.perf_counter()
    prep = _prepare_rag_context(
        db=db,
        user_id=user_id,
        query=query,
        include_drafts=include_drafts,
        guard_ms=guard_ms,
    )
    budget: HarnessBudget = prep["budget"]
    warnings: list[str] = prep["warnings"]
    detected_language: str = prep["detected_language"]
    query_english: str = prep["query_english"]
    source: AskSource = prep["source"]
    question_id_str: str | None = prep["question_id_str"]
    citations: list[dict] = prep["citations"]
    map_reduce_used: bool = prep["map_reduce_used"]
    ordered_parents: list[RetrievedParent] = prep["ordered_parents"]
    packed_context: str = prep["packed_context"]
    timings: dict[str, float] = prep["timings"]

    t_llm = time.perf_counter()
    if prep["mode"] == "repeat_hit":
        english_answer = prep["english_answer"]
    elif prep["mode"] == "bank_hit":
        default_citations = citations

        def _bank_fallback() -> dict:
            return {
                "answer": _build_bank_rule_answer(ordered_parents),
                "citations": default_citations,
            }

        gen, _ = run_harness_task(
            db=db,
            task_name="grounded_bank_answer",
            prompt_input=(
                f"{_TEACHER_ANSWER_STYLE}\n\n"
                f"Teacher question: {query_english}\n"
                f"Context:\n{packed_context}"
            ),
            schema_model=GroundedAnswerSchema,
            rule_fallback=_bank_fallback,
            budget=budget,
        )
        english_answer = sanitize_user_answer(gen.answer)
        if gen.citations:
            citations = _clean_display_citations(gen.citations)
    else:
        draft_qid, english_answer, citations = _create_draft_question_and_chunk(
            db=db,
            user_id=user_id,
            query_english=query_english,
            query_embedding=prep["query_embedding"],
            preferred_unit_id=prep["preferred_unit_id"],
            budget=budget,
        )
        question_id_str = str(draft_qid) if draft_qid is not None else None
        if draft_qid is None:
            warnings.append("no_syllabus_unit_for_draft")
    timings["llm_ms"] = round((time.perf_counter() - t_llm) * 1000, 1)

    # h. Answer translation + integrity check (skipped when language is English)
    t_trans_a = time.perf_counter()
    final_answer, answer_language, a_warnings = translate_answer_from_english(
        db=db,
        english_answer=english_answer,
        target_language=detected_language,
        budget=budget,
    )
    timings["translate_answer_ms"] = round((time.perf_counter() - t_trans_a) * 1000, 1)
    warnings.extend(a_warnings)
    final_answer = sanitize_user_answer(final_answer)

    latency_ms = max(0, int((time.perf_counter() - started) * 1000))

    # j. Log to append-only ask_log
    t_save = time.perf_counter()
    db.add(
        AskLog(
            user_id=user_id,
            query_text=redact_secrets(query),
            query_english=redact_secrets(query_english),
            answer_text=final_answer,
            answer_language=answer_language,
            source=source,
            detected_language=detected_language,
            map_reduce_used=map_reduce_used,
            latency_ms=latency_ms,
            citations=citations,
        )
    )
    db.commit()
    timings["save_history_ms"] = round((time.perf_counter() - t_save) * 1000, 1)
    timings["total_ms"] = round(latency_ms + timings["guard_ms"], 1)
    logger.info("ask_timings %s", timings)

    return {
        "answer": final_answer,
        "source": source.value,
        "citations": citations,
        "question_id": question_id_str,
        "detected_language": detected_language,
        "answer_language": answer_language,
        "map_reduce_used": map_reduce_used,
        "latency_ms": latency_ms,
        "warnings": warnings,
        "timings_ms": timings,
    }


def stream_query_with_rag(
    *,
    db: Session,
    user_id: uuid.UUID,
    query: str,
    include_drafts: bool = False,
    guard_ms: float = 0.0,
) -> Iterator[dict]:
    """Stream Quick-Ask answer events (meta, delta, done) with per-stage timing metrics."""
    started = time.perf_counter()
    prep = _prepare_rag_context(
        db=db,
        user_id=user_id,
        query=query,
        include_drafts=include_drafts,
        guard_ms=guard_ms,
    )
    budget: HarnessBudget = prep["budget"]
    warnings: list[str] = prep["warnings"]
    detected_language: str = prep["detected_language"]
    query_english: str = prep["query_english"]
    source: AskSource = prep["source"]
    question_id_str: str | None = prep["question_id_str"]
    citations: list[dict] = prep["citations"]
    map_reduce_used: bool = prep["map_reduce_used"]
    ordered_parents: list[RetrievedParent] = prep["ordered_parents"]
    packed_context: str = prep["packed_context"]
    timings: dict[str, float] = prep["timings"]

    yield {
        "event": "meta",
        "data": {
            "source": source.value,
            "citations": citations,
            "question_id": question_id_str,
            "detected_language": detected_language,
            "answer_language": detected_language,
            "map_reduce_used": map_reduce_used,
            "warnings": warnings,
        },
    }

    settings = get_settings()
    t_llm = time.perf_counter()
    first_token_ms: float | None = None
    final_answer = ""
    answer_language = detected_language

    if prep["mode"] == "bank_hit" and detected_language == "en" and settings.primary_llm_api_key:
        user_prompt = (
            f"Teacher question: {query_english}\n\n"
            f"Study material:\n{packed_context}"
        )
        raw_parts: list[str] = []
        pending_buf = ""
        try:
            token_iter, _stream_src = stream_provider_with_fallback(
                db=db,
                system_prompt=_TEACHER_ANSWER_STYLE,
                user_prompt=user_prompt,
                budget=budget,
            )
            for token in token_iter:
                raw_parts.append(token)
                pending_buf += token
                # Only hold back a suspicious tail that might become a UUID, hash, or path across chunks.
                if not _SUSPECT_TAIL_RE.search(pending_buf):
                    safe_piece = _strip_unsafe_only(pending_buf)
                    if safe_piece:
                        if first_token_ms is None:
                            first_token_ms = round((time.perf_counter() - started) * 1000 + guard_ms, 1)
                        yield {"event": "delta", "data": {"text": safe_piece}}
                    pending_buf = ""
        except Exception as exc:
            logger.warning("stream_provider_fallback_to_rule: %s", type(exc).__name__)

        if pending_buf:
            safe_tail = _strip_unsafe_only(pending_buf)
            if safe_tail:
                if first_token_ms is None:
                    first_token_ms = round((time.perf_counter() - started) * 1000 + guard_ms, 1)
                yield {"event": "delta", "data": {"text": safe_tail}}

        timings["llm_ms"] = round((time.perf_counter() - t_llm) * 1000, 1)
        timings["translate_answer_ms"] = 0.0
        assembled = sanitize_user_answer("".join(raw_parts))
        if not assembled:
            assembled = sanitize_user_answer(_build_bank_rule_answer(ordered_parents))
            if first_token_ms is None:
                first_token_ms = round((time.perf_counter() - started) * 1000 + guard_ms, 1)
            yield {"event": "delta", "data": {"text": assembled}}
        final_answer = assembled
    else:
        if prep["mode"] == "repeat_hit":
            english_answer = prep["english_answer"]
        elif prep["mode"] == "bank_hit":
            def _bank_fallback() -> dict:
                return {
                    "answer": _build_bank_rule_answer(ordered_parents),
                    "citations": citations,
                }

            gen, _ = run_harness_task(
                db=db,
                task_name="grounded_bank_answer",
                prompt_input=(
                    f"{_TEACHER_ANSWER_STYLE}\n\n"
                    f"Teacher question: {query_english}\n"
                    f"Context:\n{packed_context}"
                ),
                schema_model=GroundedAnswerSchema,
                rule_fallback=_bank_fallback,
                budget=budget,
            )
            english_answer = sanitize_user_answer(gen.answer)
            if gen.citations:
                citations = _clean_display_citations(gen.citations)
        else:
            draft_qid, english_answer, citations = _create_draft_question_and_chunk(
                db=db,
                user_id=user_id,
                query_english=query_english,
                query_embedding=prep["query_embedding"],
                preferred_unit_id=prep["preferred_unit_id"],
                budget=budget,
            )
            question_id_str = str(draft_qid) if draft_qid is not None else None
            if draft_qid is None:
                warnings.append("no_syllabus_unit_for_draft")
        timings["llm_ms"] = round((time.perf_counter() - t_llm) * 1000, 1)

        t_trans_a = time.perf_counter()
        translated, answer_language, a_warnings = translate_answer_from_english(
            db=db,
            english_answer=english_answer,
            target_language=detected_language,
            budget=budget,
        )
        timings["translate_answer_ms"] = round((time.perf_counter() - t_trans_a) * 1000, 1)
        warnings.extend(a_warnings)
        final_answer = sanitize_user_answer(translated)

        first_token_ms = round((time.perf_counter() - started) * 1000 + guard_ms, 1)
        yield {"event": "delta", "data": {"text": final_answer}}

    if first_token_ms is not None:
        timings["first_token_ms"] = first_token_ms

    latency_ms = max(0, int((time.perf_counter() - started) * 1000))
    t_save = time.perf_counter()
    db.add(
        AskLog(
            user_id=user_id,
            query_text=redact_secrets(query),
            query_english=redact_secrets(query_english),
            answer_text=final_answer,
            answer_language=answer_language,
            source=source,
            detected_language=detected_language,
            map_reduce_used=map_reduce_used,
            latency_ms=latency_ms,
            citations=citations,
        )
    )
    db.commit()
    timings["save_history_ms"] = round((time.perf_counter() - t_save) * 1000, 1)
    timings["total_ms"] = round(latency_ms + guard_ms, 1)
    logger.info("ask_stream_timings %s", timings)

    yield {
        "event": "done",
        "data": {
            "answer": final_answer,
            "source": source.value,
            "citations": citations,
            "question_id": question_id_str,
            "detected_language": detected_language,
            "answer_language": answer_language,
            "map_reduce_used": map_reduce_used,
            "latency_ms": latency_ms,
            "warnings": warnings,
            "timings_ms": timings,
        },
    }
