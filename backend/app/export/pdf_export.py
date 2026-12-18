"""Deterministic ReportLab PDF rendering with watermark and HMAC-SHA256 integrity."""

from dataclasses import dataclass
import hashlib
import hmac
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.config import get_settings

WATERMARK_TEXT = "DRAFT \u2014 CONFIDENTIAL"


@dataclass
class RenderableQuestion:
    """Question item formatted for PDF rendering."""

    position: int
    question_text: str
    marks: int
    source_file: str
    source_unit: str


def _get_hmac_key() -> bytes:
    key = get_settings().paper_hmac_key.strip()
    if len(key) < 32:
        raise RuntimeError("PAPER_HMAC_KEY must be configured with at least 32 characters.")
    return key.encode("utf-8")


def compute_sha256(data: bytes) -> str:
    """Return lowercase hex SHA-256 digest of PDF bytes."""
    return hashlib.sha256(data).hexdigest()


def compute_hmac(sha256_hex: str) -> str:
    """Compute HMAC-SHA256 over the paper's SHA-256 hex digest using PAPER_HMAC_KEY."""
    return hmac.new(_get_hmac_key(), sha256_hex.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_hmac(sha256_hex: str, signature: str) -> bool:
    """Verify an HMAC-SHA256 signature in constant time."""
    expected = compute_hmac(sha256_hex)
    return hmac.compare_digest(expected, signature)


def _draw_watermark(c: canvas.Canvas, width: float, height: float) -> None:
    c.saveState()
    c.setFillColor(colors.Color(0.75, 0.75, 0.75, alpha=0.45))
    c.setFont("Helvetica-Bold", 40)
    c.translate(width / 2.0, height / 2.0)
    c.rotate(45)
    c.drawCentredString(0, 0, WATERMARK_TEXT)
    c.restoreState()

    # Horizontal watermark stamp so pdfplumber text-layer checks read the unbroken string
    c.saveState()
    c.setFillColor(colors.grey)
    c.setFont("Helvetica-Bold", 9)
    c.drawRightString(width - 54, height - 28, WATERMARK_TEXT)
    c.restoreState()


def _wrap_text(c: canvas.Canvas, text: str, font_name: str, font_size: int, max_width: float) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip() if current else word
        if c.stringWidth(candidate, font_name, font_size) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render_paper_pdf(
    *,
    institution_name: str,
    paper_title: str,
    class_name: str,
    subject: str,
    total_marks: int,
    sets_items: dict[str, list[RenderableQuestion]],
    is_draft: bool,
) -> bytes:
    """Render deterministic exam paper PDF bytes (with diagonal watermark when is_draft=True)."""
    buf = io.BytesIO()
    width, height = letter
    # invariant=1 removes dynamic timestamps and random IDs so final PDFs regenerate identically
    c = canvas.Canvas(buf, pagesize=letter, invariant=1)
    c.setTitle(paper_title)
    c.setAuthor(institution_name)

    margin_x = 54
    max_text_width = width - 2 * margin_x

    for set_idx, (set_label, items) in enumerate(sorted(sets_items.items())):
        if set_idx > 0:
            c.showPage()

        def _start_page_header() -> float:
            if is_draft:
                _draw_watermark(c, width, height)
            c.setFillColor(colors.black)
            c.setFont("Helvetica-Bold", 14)
            c.drawCentredString(width / 2.0, height - 48, institution_name)
            c.setFont("Helvetica-Bold", 12)
            c.drawCentredString(
                width / 2.0,
                height - 68,
                f"{paper_title} - Set {set_label}",
            )
            c.setFont("Helvetica", 10)
            c.drawCentredString(
                width / 2.0,
                height - 84,
                f"Class: {class_name} | Subject: {subject} | Maximum Marks: {total_marks}",
            )
            c.line(margin_x, height - 92, width - margin_x, height - 92)
            return height - 114

        def _draw_footer(citations: list[str]) -> None:
            c.setFont("Helvetica", 7)
            c.setFillColor(colors.grey)
            footer_text = "Sources: " + "; ".join(citations)
            footer_lines = _wrap_text(c, footer_text, "Helvetica", 7, max_text_width)[:3]
            fy = 42
            for fl in footer_lines:
                c.drawString(margin_x, fy, fl)
                fy -= 9
            c.setFillColor(colors.black)

        y = _start_page_header()
        page_citations: list[str] = []

        for item in items:
            q_line = f"Q{item.position}. {item.question_text} [{item.marks} marks]"
            wrapped = _wrap_text(c, q_line, "Helvetica", 10, max_text_width)
            needed_height = len(wrapped) * 14 + 10
            if y - needed_height < 72:
                _draw_footer(page_citations)
                c.showPage()
                y = _start_page_header()
                page_citations = []

            c.setFont("Helvetica", 10)
            c.setFillColor(colors.black)
            for line in wrapped:
                c.drawString(margin_x, y, line)
                y -= 14
            y -= 8
            cite_label = f"Q{item.position}: {item.source_file} ({item.source_unit})"
            page_citations.append(cite_label)

        _draw_footer(page_citations)

    c.save()
    return buf.getvalue()
