"""Document text extraction for PDF, DOCX, TXT, and Markdown uploads."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".markdown"}


class UnsupportedDocumentError(ValueError):
    """Raised when a document type or payload cannot be extracted."""


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int
    text: str


@dataclass(frozen=True)
class ExtractedDocument:
    file_name: str
    extension: str
    mime_type: str
    pages: list[ExtractedPage]

    @property
    def page_count(self) -> int:
        return len(self.pages)


def _guess_mime(ext: str) -> str:
    return {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".txt": "text/plain",
        ".md": "text/markdown",
        ".markdown": "text/markdown",
    }.get(ext, "application/octet-stream")


def _extract_pdf(content: bytes) -> list[ExtractedPage]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    pages: list[ExtractedPage] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(ExtractedPage(page_number=idx, text=text))
    if not pages:
        raise UnsupportedDocumentError("PDF contains no extractable text (scanned PDFs require OCR).")
    return pages


def _extract_docx(content: bytes) -> list[ExtractedPage]:
    from docx import Document

    doc = Document(io.BytesIO(content))
    blocks: list[str] = []
    for paragraph in doc.paragraphs:
        txt = paragraph.text.strip()
        if txt:
            blocks.append(txt)
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                blocks.append(" | ".join(cells))
    full_text = "\n\n".join(blocks).strip()
    if not full_text:
        raise UnsupportedDocumentError("DOCX contains no extractable text.")
    return [ExtractedPage(page_number=1, text=full_text)]


def _extract_text_or_markdown(content: bytes) -> list[ExtractedPage]:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        text = content.decode("latin-1", errors="replace")
    clean = text.strip()
    if not clean:
        raise UnsupportedDocumentError("Text/Markdown file is empty.")
    # Split Markdown/plain text into logical pages on explicit form-feeds if present
    sections = [s.strip() for s in clean.split("\f") if s.strip()]
    return [ExtractedPage(page_number=idx, text=sec) for idx, sec in enumerate(sections, start=1)]


def extract_document(file_name: str, content: bytes, *, max_bytes: int = 10_485_760) -> ExtractedDocument:
    """Validate and extract structured pages from PDF, DOCX, TXT, or Markdown bytes."""
    if not content:
        raise UnsupportedDocumentError("Uploaded file is empty.")
    if len(content) > max_bytes:
        raise UnsupportedDocumentError(f"File exceeds maximum allowed size ({max_bytes} bytes).")

    ext = Path(file_name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedDocumentError(
            f"Unsupported file extension '{ext}'. Allowed: {sorted(SUPPORTED_EXTENSIONS)}"
        )

    if ext == ".pdf":
        if not content.lstrip().startswith(b"%PDF-"):
            raise UnsupportedDocumentError("Invalid PDF signature (file does not start with %PDF-).")
        pages = _extract_pdf(content)
    elif ext == ".docx":
        if not content.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            raise UnsupportedDocumentError("Invalid DOCX signature (file is not a valid ZIP/OOXML archive).")
        pages = _extract_docx(content)
    else:
        pages = _extract_text_or_markdown(content)

    return ExtractedDocument(
        file_name=Path(file_name).name,
        extension=ext,
        mime_type=_guess_mime(ext),
        pages=pages,
    )
