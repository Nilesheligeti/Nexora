"""Sentence/paragraph-aware overlapping text chunker with deterministic SHA-256 IDs."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from app.retrieval.extractor import ExtractedDocument


@dataclass(frozen=True)
class DocumentChunk:
    chunk_id: str
    document_id: str
    workspace_id: str
    owner_user_id: str
    visibility: str
    file_name: str
    page_number: int
    chunk_index: int
    text: str


def split_text(text: str, *, chunk_size: int = 900, chunk_overlap: int = 150) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    chunk_size = max(150, int(chunk_size))
    chunk_overlap = max(0, min(int(chunk_overlap), chunk_size // 2))

    units = [u.strip() for u in re.split(r"(?<=[.!?])\s+|\n{2,}", clean) if u.strip()]
    chunks: list[str] = []
    current = ""
    for unit in units:
        if len(unit) > chunk_size:
            if current:
                chunks.append(current.strip())
                current = ""
            step = max(1, chunk_size - chunk_overlap)
            chunks.extend(unit[i : i + chunk_size].strip() for i in range(0, len(unit), step))
            continue
        candidate = f"{current} {unit}".strip() if current else unit
        if current and len(candidate) > chunk_size:
            chunks.append(current.strip())
            tail = current[-chunk_overlap:].strip() if chunk_overlap else ""
            current = f"{tail} {unit}".strip() if tail else unit
        else:
            current = candidate
    if current:
        chunks.append(current.strip())
    return [c for c in chunks if c]


def chunk_document(
    extracted: ExtractedDocument,
    *,
    document_id: str,
    workspace_id: str,
    owner_user_id: str,
    visibility: str = "private",
    chunk_size: int = 900,
    chunk_overlap: int = 150,
    max_chunks: int = 1500,
) -> list[DocumentChunk]:
    chunks: list[DocumentChunk] = []
    global_idx = 0
    for page in extracted.pages:
        for text in split_text(page.text, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
            digest = hashlib.sha256(
                f"{workspace_id}|{document_id}|{page.page_number}|{global_idx}|{text}".encode("utf-8")
            ).hexdigest()
            chunks.append(
                DocumentChunk(
                    chunk_id=digest,
                    document_id=document_id,
                    workspace_id=workspace_id,
                    owner_user_id=owner_user_id,
                    visibility=visibility,
                    file_name=extracted.file_name,
                    page_number=page.page_number,
                    chunk_index=global_idx,
                    text=text,
                )
            )
            global_idx += 1
            if global_idx >= max_chunks:
                return chunks
    return chunks
