"""Structure-aware (and fixed-window comparison) two-tier PDR chunking."""

from dataclasses import dataclass, field
import re

from app.pipeline.parsers import ParsedBlock

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+")


@dataclass
class ChildChunkSpec:
    """Child chunk specification pointing to a ParentSectionSpec."""

    text: str
    marks: int | None = None
    unit: str | None = None
    bloom_level: str | None = None
    is_question: bool = False


@dataclass
class ParentSectionSpec:
    """Two-tier PDR parent section containing full context and child chunks."""

    title: str
    text: str
    token_estimate: int
    children: list[ChildChunkSpec] = field(default_factory=list)


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _split_narrative_sentences(text: str, max_chars: int = 300) -> list[str]:
    """Group sentences into child chunks of at most 300 characters."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    sentences = _SENTENCE_SPLIT_RE.split(cleaned)
    chunks: list[str] = []
    current = ""

    for sentence in sentences:
        s = sentence.strip()
        if not s:
            continue
        if len(s) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            words = s.split()
            buf = ""
            for w in words:
                candidate = f"{buf} {w}".strip() if buf else w
                if len(candidate) <= max_chars:
                    buf = candidate
                else:
                    if buf:
                        chunks.append(buf)
                    buf = w[:max_chars]
            if buf:
                chunks.append(buf)
        else:
            candidate = f"{current} {s}".strip() if current else s
            if len(candidate) <= max_chars:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = s

    if current:
        chunks.append(current)
    return chunks


def _table_rows_to_children(
    rows: list[list[str]],
    *,
    treat_rows_as_questions: bool,
) -> list[ChildChunkSpec]:
    """Convert extracted table rows into child chunks, parsing question/marks/Bloom columns when applicable."""
    non_empty_rows = [r for r in rows if any(c.strip() for c in r)]
    if not non_empty_rows:
        return []

    if treat_rows_as_questions and len(non_empty_rows) >= 2:
        headers = [re.sub(r"\s+", " ", c.strip().lower().rstrip(".:")) for c in non_empty_rows[0]]
        q_idx = next(
            (idx for idx, h in enumerate(headers) if h in {"question", "question_text", "questions", "text"}),
            None,
        )
        marks_idx = next(
            (idx for idx, h in enumerate(headers) if h in {"marks", "mark", "points"}),
            None,
        )
        bloom_idx = next(
            (idx for idx, h in enumerate(headers) if "bloom" in h),
            None,
        )
        if q_idx is not None or marks_idx is not None:
            out: list[ChildChunkSpec] = []
            for row in non_empty_rows[1:]:
                if q_idx is not None and q_idx < len(row):
                    raw_q = re.sub(r"\s+", " ", row[q_idx]).strip()
                else:
                    raw_q = " | ".join(re.sub(r"\s+", " ", c).strip() for c in row if c.strip())
                if not raw_q:
                    continue
                parsed_marks: int | None = None
                if marks_idx is not None and marks_idx < len(row):
                    m_match = re.search(r"\d+", row[marks_idx])
                    if m_match:
                        parsed_marks = int(m_match.group(0))
                parsed_bloom: str | None = None
                if bloom_idx is not None and bloom_idx < len(row):
                    b_val = re.sub(r"\s+", " ", row[bloom_idx]).strip().lower()
                    if b_val:
                        parsed_bloom = b_val
                out.append(
                    ChildChunkSpec(
                        text=raw_q,
                        marks=parsed_marks,
                        bloom_level=parsed_bloom,
                        is_question=True,
                    )
                )
            if out:
                return out

    return [
        ChildChunkSpec(
            text=" | ".join(re.sub(r"\s+", " ", cell).strip() for cell in row if cell.strip()),
            is_question=treat_rows_as_questions,
        )
        for row in non_empty_rows
    ]


def chunk_blocks(
    blocks: list[ParsedBlock],
    *,
    default_title: str,
    mode: str = "structure",
    treat_rows_as_questions: bool = False,
) -> list[ParentSectionSpec]:
    """Split parsed document blocks into two-tier parent sections and child chunks."""
    if not blocks:
        return []

    if mode == "fixed":
        full_text = "\n".join(b.text for b in blocks if b.text.strip())
        if not full_text.strip():
            return []
        window = 500
        children = [
            ChildChunkSpec(text=full_text[i : i + window])
            for i in range(0, len(full_text), window)
            if full_text[i : i + window].strip()
        ]
        return [
            ParentSectionSpec(
                title=default_title,
                text=full_text,
                token_estimate=_estimate_tokens(full_text),
                children=children,
            )
        ]

    # Structure-aware chunking: headings, paragraphs, tables (tables never split), rows
    sections: list[ParentSectionSpec] = []
    current_title = default_title
    current_lines: list[str] = []
    current_children: list[ChildChunkSpec] = []

    def _flush_current() -> None:
        if current_lines or current_children:
            body_text = "\n".join(current_lines).strip()
            if body_text:
                sections.append(
                    ParentSectionSpec(
                        title=current_title,
                        text=body_text,
                        token_estimate=_estimate_tokens(body_text),
                        children=list(current_children),
                    )
                )
        current_lines.clear()
        current_children.clear()

    for block in blocks:
        if block.block_type == "heading":
            _flush_current()
            current_title = block.text.strip() or default_title
            current_lines.append(current_title)
        elif block.block_type == "table":
            # Keep an immediately preceding empty heading attached to this table section
            heading_prefix = ""
            if current_lines and not current_children:
                heading_prefix = "\n".join(current_lines).strip()
                current_lines.clear()
            else:
                _flush_current()
            table_children = _table_rows_to_children(
                block.rows,
                treat_rows_as_questions=treat_rows_as_questions,
            )
            if not table_children and block.text.strip():
                table_children = [ChildChunkSpec(text=block.text.strip())]
            full_table_text = (
                f"{heading_prefix}\n{block.text.strip()}" if heading_prefix else block.text.strip()
            )
            sections.append(
                ParentSectionSpec(
                    title=current_title,
                    text=full_table_text,
                    token_estimate=_estimate_tokens(full_table_text),
                    children=table_children,
                )
            )
        elif block.block_type == "row":
            current_lines.append(block.text.strip())
            current_children.append(
                ChildChunkSpec(
                    text=block.text.strip(),
                    marks=block.marks,
                    unit=block.unit,
                    bloom_level=block.bloom_level,
                    is_question=treat_rows_as_questions,
                )
            )
        else:  # paragraph
            text = block.text.strip()
            if not text:
                continue
            current_lines.append(text)
            for piece in _split_narrative_sentences(text, max_chars=300):
                current_children.append(
                    ChildChunkSpec(
                        text=piece,
                        is_question=treat_rows_as_questions,
                    )
                )

    _flush_current()
    return sections
