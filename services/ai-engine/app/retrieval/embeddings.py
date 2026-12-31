"""Embedding backends (Ollama nomic-embed-text, OpenAI, and deterministic local hash)."""

from __future__ import annotations

import hashlib
import math
import os
from abc import ABC, abstractmethod

import httpx

from app.retrieval.bm25 import tokenize


class BaseEmbedder(ABC):
    name: str
    dimension: int

    @abstractmethod
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Generate embedding vectors for a batch of document texts."""

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class LocalHashEmbedder(BaseEmbedder):
    """Deterministic L2-normalized feature-hashing embedder (zero external deps or downloads)."""

    def __init__(self, dimension: int = 256) -> None:
        self.dimension = dimension
        self.name = f"local_hash_{dimension}"

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dimension
        tokens = tokenize(text)
        features = tokens + [f"{a}:{b}" for a, b in zip(tokens, tokens[1:])]
        for feat in features:
            digest = hashlib.sha256(feat.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dimension
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


class OllamaEmbedder(BaseEmbedder):
    """Real semantic embeddings via local Ollama (`nomic-embed-text:latest`, 768d)."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        model: str = "nomic-embed-text:latest",
        timeout_seconds: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.dimension = 768
        self.name = f"ollama_{model.replace(':', '_').replace('/', '_')}"

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        with httpx.Client(timeout=self.timeout_seconds) as client:
            resp = client.post(
                f"{self.base_url}/api/embed",
                json={"model": self.model, "input": texts},
            )
            resp.raise_for_status()
            data = resp.json()
        embeddings = data.get("embeddings") or []
        if embeddings:
            self.dimension = len(embeddings[0])
        return [[float(x) for x in vec] for vec in embeddings]


def build_embedder(backend: str | None = None) -> BaseEmbedder:
    selected = (backend or os.getenv("RAG_EMBEDDING_BACKEND", "local_hash")).strip().lower()
    if selected == "ollama":
        return OllamaEmbedder(
            base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
            model=os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text:latest"),
        )
    return LocalHashEmbedder(dimension=256)
