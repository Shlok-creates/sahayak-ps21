"""Rule-first question tagging, Bloom level classification, and difficulty scoring."""

from typing import Literal
import uuid

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LearningObjective, QuestionDifficulty
from app.pipeline.harness import HarnessBudget, run_harness_task

BLOOM_LEVELS: tuple[str, ...] = (
    "remember",
    "understand",
    "apply",
    "analyze",
    "evaluate",
    "create",
)

_BLOOM_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("create", ("design", "construct", "formulate", "create", "invent", "propose", "develop")),
    ("evaluate", ("evaluate", "justify", "critique", "assess", "defend", "judge", "argue")),
    ("analyze", ("analyze", "analyse", "compare", "contrast", "differentiate", "distinguish", "examine")),
    ("apply", ("apply", "calculate", "solve", "derive", "compute", "demonstrate", "implement")),
    ("understand", ("explain", "describe", "summarize", "summarise", "discuss", "interpret", "classify")),
)


class TaggingSchema(BaseModel):
    bloom_level: Literal["remember", "understand", "apply", "analyze", "evaluate", "create"]
    difficulty: Literal["easy", "medium", "hard"]
    difficulty_reason: str = Field(max_length=159)
    learning_objective_id: str | None = None


def infer_bloom_rule(question_text: str, hint: str | None = None) -> str:
    """Infer Bloom taxonomy level from explicit hint or verb keywords."""
    if hint:
        normalized = hint.strip().lower()
        if normalized in BLOOM_LEVELS:
            return normalized

    lowered = question_text.lower()
    for level, verbs in _BLOOM_KEYWORDS:
        if any(verb in lowered for verb in verbs):
            return level
    return "remember"


def score_difficulty_rule(marks: int, bloom_level: str) -> tuple[QuestionDifficulty, str]:
    """Deterministic difficulty rule returning enum value and <160 char reason."""
    if marks >= 8:
        return QuestionDifficulty.HARD, f"Rule: marks ({marks}) >= 8"
    if bloom_level in {"analyze", "evaluate", "create"}:
        return QuestionDifficulty.HARD, f"Rule: Bloom level '{bloom_level}' is high-order"
    if 3 <= marks <= 7:
        return QuestionDifficulty.MEDIUM, f"Rule: marks ({marks}) in 3..7"
    if bloom_level == "apply":
        return QuestionDifficulty.MEDIUM, "Rule: Bloom level is 'apply'"
    return QuestionDifficulty.EASY, f"Rule: marks ({marks}) < 3 and Bloom '{bloom_level}'"


def tag_question(
    *,
    db: Session,
    unit_id: uuid.UUID,
    question_text: str,
    marks: int | None = None,
    bloom_hint: str | None = None,
    budget: HarnessBudget | None = None,
) -> tuple[str, QuestionDifficulty, str, uuid.UUID | None, str]:
    """Tag Bloom level, difficulty, reason, and validated LO using rules then harness."""
    effective_marks = marks if marks is not None and marks > 0 else 2
    rule_bloom = infer_bloom_rule(question_text, bloom_hint)
    rule_diff, rule_reason = score_difficulty_rule(effective_marks, rule_bloom)

    valid_los = db.scalars(
        select(LearningObjective).where(LearningObjective.unit_id == unit_id)
    ).all()
    valid_lo_ids = {str(lo.id) for lo in valid_los}

    def _fallback() -> dict:
        return {
            "bloom_level": rule_bloom,
            "difficulty": rule_diff.value,
            "difficulty_reason": rule_reason[:159],
            "learning_objective_id": None,
        }

    lo_summary = ", ".join(f"{lo.id}: {lo.objective_text[:60]}" for lo in valid_los[:10]) or "none"
    prompt_input = (
        f"Question: {question_text[:500]}\n"
        f"Marks: {effective_marks}\n"
        f"Available learning objective IDs: {lo_summary}"
    )

    result, source = run_harness_task(
        db=db,
        task_name="tag_question_difficulty",
        prompt_input=prompt_input,
        schema_model=TaggingSchema,
        rule_fallback=_fallback,
        budget=budget,
    )

    matched_lo: uuid.UUID | None = None
    if result.learning_objective_id and result.learning_objective_id in valid_lo_ids:
        matched_lo = uuid.UUID(result.learning_objective_id)

    reason = (result.difficulty_reason or rule_reason).strip()[:159]
    return (
        result.bloom_level,
        QuestionDifficulty(result.difficulty),
        reason,
        matched_lo,
        source,
    )
