"""Repeat Guard duplicate and similarity detection using SHA-256 and pgvector."""

from dataclasses import dataclass
import hashlib
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Question

_WS_RE = re.compile(r"\s+")


@dataclass
class RepeatCheckResult:
    """Outcome of checking a candidate question against existing questions."""

    band: str  # "red" | "yellow" | "green"
    text_sha256: str
    max_similarity: float
    should_insert: bool
    needs_review: bool


def normalize_question_text(text: str) -> str:
    """Normalize question text by lowercasing and collapsing whitespace."""
    return _WS_RE.sub(" ", text.lower()).strip()


def compute_text_sha256(text: str) -> str:
    """Compute SHA-256 hex digest of normalized question text."""
    return hashlib.sha256(normalize_question_text(text).encode("utf-8")).hexdigest()


def check_repeat_guard(
    db: Session,
    *,
    question_text: str,
    embedding: list[float],
) -> RepeatCheckResult:
    """Classify a candidate question into Red (>=0.85 or exact hash), Yellow (0.65-0.84), or Green."""
    text_hash = compute_text_sha256(question_text)

    exact_match = db.scalar(
        select(Question.id).where(Question.text_sha256 == text_hash).limit(1)
    )
    if exact_match is not None:
        return RepeatCheckResult(
            band="red",
            text_sha256=text_hash,
            max_similarity=1.0,
            should_insert=False,
            needs_review=False,
        )

    distance_expr = Question.embedding.cosine_distance(embedding)
    nearest_distance = db.scalar(
        select(distance_expr)
        .where(Question.embedding.is_not(None))
        .order_by(distance_expr.asc())
        .limit(1)
    )

    similarity = max(0.0, 1.0 - float(nearest_distance)) if nearest_distance is not None else 0.0

    if similarity >= 0.85:
        return RepeatCheckResult(
            band="red",
            text_sha256=text_hash,
            max_similarity=similarity,
            should_insert=False,
            needs_review=False,
        )
    if similarity >= 0.65:
        return RepeatCheckResult(
            band="yellow",
            text_sha256=text_hash,
            max_similarity=similarity,
            should_insert=True,
            needs_review=True,
        )
    return RepeatCheckResult(
        band="green",
        text_sha256=text_hash,
        max_similarity=similarity,
        should_insert=True,
        needs_review=False,
    )
