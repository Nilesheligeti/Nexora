"""Deterministic reranker and context-filtering pipeline for retrieved RAG chunks."""

from __future__ import annotations

import re
from typing import Any

from app.retrieval.bm25 import tokenize

_INJECTION_RE = re.compile(
    r"(?i)(ignore\s+(all\s+)?(previous|prior|system)\s+instructions|"
    r"reveal\s+(the\s+)?system\s+prompt|"
    r"execute\s+(this|the)\s+(command|tool))"
)


def _term_coverage(query_tokens: set[str], text_tokens: set[str]) -> float:
    if not query_tokens:
        return 0.0
    return len(query_tokens & text_tokens) / len(query_tokens)


def _bigram_bonus(query: str, text: str) -> float:
    q_toks = tokenize(query)
    if len(q_toks) < 2:
        return 0.0
    text_lower = text.lower()
    hits = sum(1 for a, b in zip(q_toks, q_toks[1:]) if f"{a} {b}" in text_lower)
    return hits / (len(q_toks) - 1)


def rerank_and_filter(
    query: str,
    candidates: list[dict[str, Any]],
    *,
    top_k: int = 5,
    min_score: float = 0.01,
    quarantine_injections: bool = True,
) -> tuple[list[dict[str, Any]], int]:
    """Rerank fused candidates by RRF + query term coverage + phrase proximity, dropping unsafe/low-signal chunks.

    Returns `(selected_chunks, quarantined_count)`.
    """
    q_tokens = set(tokenize(query))
    scored: list[dict[str, Any]] = []
    quarantined = 0

    for item in candidates:
        text = str(item.get("text") or "")
        if quarantine_injections and _INJECTION_RE.search(text):
            quarantined += 1
            continue

        t_tokens = set(tokenize(text))
        coverage = _term_coverage(q_tokens, t_tokens)
        bigram = _bigram_bonus(query, text)
        rrf = float(item.get("rrf_score") or 0.0)
        final_score = round((rrf * 10.0) + (coverage * 0.65) + (bigram * 0.35), 4)

        if final_score < min_score and coverage == 0.0:
            continue
        scored.append(
            {
                **item,
                "coverage": round(coverage, 3),
                "rerank_score": final_score,
            }
        )

    scored.sort(key=lambda c: (-float(c["rerank_score"]), str(c.get("document_id", "")), int(c.get("page_number", 1))))
    return scored[: max(1, top_k)], quarantined
