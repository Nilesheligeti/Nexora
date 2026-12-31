"""Reusable BM25 lexical retrieval index and Reciprocal Rank Fusion."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence


def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) > 1]


class BM25Index:
    """Precomputed BM25 postings index supporting fast lexical ranking."""

    def __init__(self, docs: Sequence[str], *, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1 = k1
        self._b = b
        freqs = [Counter(tokenize(d)) for d in docs]
        lengths = [sum(f.values()) for f in freqs]
        avg_len = (sum(lengths) / len(lengths)) if lengths else 1.0
        avg_len = avg_len or 1.0

        df: Counter[str] = Counter()
        for f in freqs:
            for term in f:
                df[term] += 1

        n_docs = max(1, len(docs))
        idf = {
            term: math.log(1.0 + (n_docs - count + 0.5) / (count + 0.5))
            for term, count in df.items()
        }
        postings: dict[str, list[tuple[int, float]]] = {}
        for idx, f in enumerate(freqs):
            doc_len = max(1, lengths[idx])
            for term, tf in f.items():
                denom = tf + k1 * (1.0 - b + b * (doc_len / avg_len))
                score = idf[term] * ((tf * (k1 + 1.0)) / max(1e-9, denom))
                postings.setdefault(term, []).append((idx, score))
        self._postings = postings

    def rank(self, query: str, top_k: int = 10) -> list[tuple[int, float]]:
        scores: dict[int, float] = {}
        for term in tokenize(query):
            for idx, weight in self._postings.get(term, ()):
                scores[idx] = scores.get(idx, 0.0) + weight
        return sorted(scores.items(), key=lambda item: (-item[1], item[0]))[: max(1, top_k)]


def reciprocal_rank_fusion(
    vector_ranked: Sequence[tuple[str, float]],
    bm25_ranked: Sequence[tuple[str, float]],
    *,
    rrf_k: int = 60,
) -> dict[str, dict[str, float]]:
    """Fuse vector and lexical rankings keyed by chunk_id using RRF."""
    fused: dict[str, dict[str, float]] = {}
    for rank, (chunk_id, score) in enumerate(vector_ranked, start=1):
        rec = fused.setdefault(chunk_id, {"fused": 0.0, "vector": 0.0, "bm25": 0.0})
        rec["vector"] = float(score)
        rec["fused"] += 1.0 / (rrf_k + rank)
    for rank, (chunk_id, score) in enumerate(bm25_ranked, start=1):
        rec = fused.setdefault(chunk_id, {"fused": 0.0, "vector": 0.0, "bm25": 0.0})
        rec["bm25"] = float(score)
        rec["fused"] += 1.0 / (rrf_k + rank)
    return fused
