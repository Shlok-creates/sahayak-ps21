"""File validation and structured parsing for PDF, DOCX, XLSX, and CSV uploads."""

from dataclasses import dataclass, field
import hashlib
import io
from pathlib import Path
import re
import zipfile

from docx import Document
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from fastapi import HTTPException, status
import pandas as pd
import pdfplumber

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".csv"}
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


@dataclass
class ParsedBlock:
    """A structural block extracted from an uploaded document."""

    block_type: str  # "heading" | "paragraph" | "table" | "row"
    text: str
    rows: list[list[str]] = field(default_factory=list)
    marks: int | None = None
    unit: str | None = None
    bloom_level: str | None = None


@dataclass
class ParsedDocument:
    """Full parsed representation of an uploaded file (never kept on disk)."""

    file_name: str
    file_sha256: str
    blocks: list[ParsedBlock]
    cells: list[str]
    row_count: int


def sanitize_filename(raw_name: str | None) -> str:
    """Validate and sanitize an uploaded filename; reject traversal and path separators."""
    if not raw_name or not raw_name.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename is required",
        )
    if "/" in raw_name or "\\" in raw_name or ".." in raw_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename must not contain path separators or '..'",
        )
    cleaned = _CONTROL_CHAR_RE.sub("", raw_name).strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename",
        )
    return cleaned


def validate_file_type_and_size(file_name: str, raw_bytes: bytes, max_mb: int) -> str:
    """Enforce size cap (413) and extension + magic-byte allowlist (415)."""
    max_bytes = max_mb * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {max_mb} MB",
        )

    ext = Path(file_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported file extension: {ext}",
        )

    if ext == ".pdf":
        if not raw_bytes.startswith(b"%PDF"):
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="File magic bytes do not match PDF",
            )
    elif ext == ".docx":
        _validate_zip_member(raw_bytes, "word/document.xml", "DOCX")
    elif ext == ".xlsx":
        _validate_zip_member(raw_bytes, "xl/workbook.xml", "XLSX")
    elif ext == ".csv":
        if raw_bytes.startswith((b"%PDF", b"PK\x03\x04", b"\x89PNG", b"\xff\xd8\xff")) or b"\x00" in raw_bytes:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail="File content does not match CSV text",
            )
        try:
            raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            try:
                raw_bytes.decode("latin-1")
            except UnicodeDecodeError as exc:
                raise HTTPException(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    detail="CSV file is not valid text",
                ) from exc

    return ext


def _validate_zip_member(raw_bytes: bytes, required_member: str, label: str) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            if required_member not in zf.namelist():
                raise HTTPException(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    detail=f"ZIP archive missing {required_member} for {label}",
                )
    except zipfile.BadZipFile as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"File magic bytes do not match {label} ZIP container",
        ) from exc


def _parse_int_or_none(val) -> int | None:
    if val is None:
        return None
    text = str(val).strip()
    if not text or text.lower() == "nan":
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def _parse_str_or_none(val) -> str | None:
    if val is None:
        return None
    text = str(val).strip()
    if not text or text.lower() == "nan":
        return None
    return text


def _extract_tabular_blocks(df: pd.DataFrame) -> tuple[list[ParsedBlock], list[str], int]:
    """Convert a DataFrame into structured row blocks and collect all cell strings."""
    blocks: list[ParsedBlock] = []
    cells: list[str] = []
    cols_lower = {str(c).strip().lower(): c for c in df.columns}

    text_col = next(
        (cols_lower[k] for k in ("question_text", "question", "text", "objective_text", "objective", "content", "description") if k in cols_lower),
        None,
    )
    marks_col = next((cols_lower[k] for k in ("marks", "mark", "points") if k in cols_lower), None)
    unit_col = next((cols_lower[k] for k in ("unit", "unit_title", "source_unit") if k in cols_lower), None)
    bloom_col = next((cols_lower[k] for k in ("bloom_level", "bloom") if k in cols_lower), None)

    for col in df.columns:
        col_str = str(col).strip()
        if col_str:
            cells.append(col_str)

    row_count = 0
    for _, row in df.iterrows():
        row_cells = []
        for col in df.columns:
            val = _parse_str_or_none(row[col])
            if val is not None:
                cells.append(val)
                row_cells.append(val)

        if not row_cells:
            continue

        row_count += 1
        main_text = _parse_str_or_none(row[text_col]) if text_col is not None else " | ".join(row_cells)
        if not main_text:
            main_text = " | ".join(row_cells)

        blocks.append(
            ParsedBlock(
                block_type="row",
                text=main_text,
                rows=[row_cells],
                marks=_parse_int_or_none(row[marks_col]) if marks_col is not None else None,
                unit=_parse_str_or_none(row[unit_col]) if unit_col is not None else None,
                bloom_level=_parse_str_or_none(row[bloom_col]) if bloom_col is not None else None,
            )
        )

    return blocks, cells, row_count


def _parse_pdf(raw_bytes: bytes) -> tuple[list[ParsedBlock], list[str], int]:
    blocks: list[ParsedBlock] = []
    cells: list[str] = []
    row_count = 0

    with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
        for page in pdf.pages:
            found_tables = page.find_tables() or []
            table_bboxes = [t.bbox for t in found_tables]
            tables = [t.extract() for t in found_tables] or (page.extract_tables() or [])
            table_cell_texts: set[str] = set()
            for table in tables:
                cleaned_rows: list[list[str]] = []
                for row in table:
                    cleaned_row = [str(c).strip() if c is not None else "" for c in row]
                    if any(cleaned_row):
                        cleaned_rows.append(cleaned_row)
                        for cell in cleaned_row:
                            if cell:
                                cells.append(cell)
                                table_cell_texts.add(cell)
                if cleaned_rows:
                    table_text = "\n".join(" | ".join(r) for r in cleaned_rows)
                    blocks.append(ParsedBlock(block_type="table", text=table_text, rows=cleaned_rows))
                    row_count += len(cleaned_rows)

            if table_bboxes:
                outside_page = page.filter(
                    lambda obj, bboxes=table_bboxes: not any(
                        b[0] <= (obj.get("x0", 0) + obj.get("x1", 0)) / 2 <= b[2]
                        and b[1] <= (obj.get("top", 0) + obj.get("bottom", 0)) / 2 <= b[3]
                        for b in bboxes
                    )
                )
                page_text = outside_page.extract_text() or ""
            else:
                page_text = page.extract_text() or ""
            for line in page_text.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped in table_cell_texts:
                    continue
                cells.append(stripped)
                is_heading = len(stripped) <= 80 and (stripped.isupper() or stripped.endswith(":"))
                blocks.append(
                    ParsedBlock(
                        block_type="heading" if is_heading else "paragraph",
                        text=stripped,
                    )
                )
                if not is_heading:
                    row_count += 1

    return blocks, cells, row_count


def _parse_docx(raw_bytes: bytes) -> tuple[list[ParsedBlock], list[str], int]:
    doc = Document(io.BytesIO(raw_bytes))
    blocks: list[ParsedBlock] = []
    cells: list[str] = []
    row_count = 0

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            cells.append(text)
            style_name = (para.style.name or "").lower() if para.style else ""
            if "heading" in style_name or "title" in style_name:
                blocks.append(ParsedBlock(block_type="heading", text=text))
            else:
                blocks.append(ParsedBlock(block_type="paragraph", text=text))
                row_count += 1
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            cleaned_rows: list[list[str]] = []
            for row in tbl.rows:
                cleaned_row = [cell.text.strip() for cell in row.cells]
                if any(cleaned_row):
                    cleaned_rows.append(cleaned_row)
                    for cell_text in cleaned_row:
                        if cell_text:
                            cells.append(cell_text)
            if cleaned_rows:
                table_text = "\n".join(" | ".join(r) for r in cleaned_rows)
                blocks.append(ParsedBlock(block_type="table", text=table_text, rows=cleaned_rows))
                row_count += len(cleaned_rows)

    return blocks, cells, row_count


def parse_uploaded_bytes(file_name: str, raw_bytes: bytes, max_mb: int) -> ParsedDocument:
    """Validate and parse an uploaded PDF, DOCX, XLSX, or CSV entirely in memory."""
    safe_name = sanitize_filename(file_name)
    ext = validate_file_type_and_size(safe_name, raw_bytes, max_mb=max_mb)
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    if ext == ".pdf":
        blocks, cells, row_count = _parse_pdf(raw_bytes)
    elif ext == ".docx":
        blocks, cells, row_count = _parse_docx(raw_bytes)
    elif ext == ".xlsx":
        df = pd.read_excel(io.BytesIO(raw_bytes), engine="openpyxl")
        blocks, cells, row_count = _extract_tabular_blocks(df)
    elif ext == ".csv":
        df = pd.read_csv(io.BytesIO(raw_bytes))
        blocks, cells, row_count = _extract_tabular_blocks(df)
    else:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Unsupported file type")

    return ParsedDocument(
        file_name=safe_name,
        file_sha256=file_sha256,
        blocks=blocks,
        cells=cells,
        row_count=row_count,
    )
