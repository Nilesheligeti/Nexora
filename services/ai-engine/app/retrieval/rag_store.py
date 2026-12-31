"""Hybrid RAG store integrating ChromaDB + BM25 + RRF + Reranking + Strict Tenant Isolation."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from app.retrieval.bm25 import BM25Index, reciprocal_rank_fusion
from app.retrieval.chunker import DocumentChunk, chunk_document
from app.retrieval.embeddings import BaseEmbedder, build_embedder
from app.retrieval.extractor import extract_document
from app.retrieval.knowledge_graph import NetworkXKnowledgeGraph
from app.retrieval.reranker import rerank_and_filter


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


class HybridRAGStore:
    """Persistent document intelligence store supporting PDF/DOCX/TXT/MD, ChromaDB + BM25 + RRF + Rerank + KG."""

    def __init__(
        self,
        persist_dir: str | Path = "data/rag",
        *,
        embedder: BaseEmbedder | None = None,
        prefer_chromadb: bool = True,
        kg_store: NetworkXKnowledgeGraph | None = None,
    ) -> None:
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder or build_embedder()
        self.collection_name = f"agentforge_docs_{self.embedder.name}"
        self.kg = kg_store or NetworkXKnowledgeGraph(self.persist_dir / "knowledge_graph.json")

        self._chroma_client = None
        self._chroma_collection = None
        self._backend_name = "json_vector_store"
        self._fallback_path = self.persist_dir / f"{self.collection_name}.json"
        self._records: dict[str, dict[str, Any]] = {}

        if prefer_chromadb:
            try:
                import chromadb  # type: ignore

                chroma_dir = self.persist_dir / "chroma_db"
                chroma_dir.mkdir(parents=True, exist_ok=True)
                self._chroma_client = chromadb.PersistentClient(path=str(chroma_dir))
                self._chroma_collection = self._chroma_client.get_or_create_collection(
                    name=self.collection_name,
                    metadata={"hnsw:space": "cosine"},
                )
                self._backend_name = "chromadb"
            except Exception:
                self._chroma_client = None
                self._chroma_collection = None

        if self._backend_name != "chromadb":
            self._load_fallback()

    @property
    def backend(self) -> str:
        return self._backend_name

    def _load_fallback(self) -> None:
        if not self._fallback_path.exists():
            return
        try:
            data = json.loads(self._fallback_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._records = data
        except Exception:
            self._records = {}

    def _save_fallback(self) -> None:
        self._fallback_path.write_text(json.dumps(self._records), encoding="utf-8")

    def _is_accessible(self, meta: dict[str, Any], *, workspace_id: str, user_id: str) -> bool:
        if meta.get("workspace_id") != workspace_id:
            return False
        if meta.get("visibility") == "workspace":
            return True
        return str(meta.get("owner_user_id") or "") == user_id

    def ingest_file(
        self,
        *,
        document_id: str,
        workspace_id: str,
        owner_user_id: str,
        file_name: str,
        content: bytes,
        visibility: str = "private",
        chunk_size: int = 900,
        chunk_overlap: int = 150,
    ) -> dict[str, Any]:
        """Extract, chunk, embed, index into ChromaDB (or persistent fallback), and extract KG triples."""
        extracted = extract_document(file_name, content)
        chunks = chunk_document(
            extracted,
            document_id=document_id,
            workspace_id=workspace_id,
            owner_user_id=owner_user_id,
            visibility=visibility,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        embeddings = self.embedder.embed_documents([c.text for c in chunks])
        file_sha256 = hashlib.sha256(content).hexdigest()

        # Replace any previous chunks for same document_id
        self.delete_document(workspace_id=workspace_id, document_id=document_id)

        ids = [c.chunk_id for c in chunks]
        texts = [c.text for c in chunks]
        metadatas = [
            {
                "document_id": c.document_id,
                "workspace_id": c.workspace_id,
                "owner_user_id": c.owner_user_id,
                "visibility": c.visibility,
                "file_name": c.file_name,
                "page_number": c.page_number,
                "chunk_index": c.chunk_index,
                "file_sha256": file_sha256,
            }
            for c in chunks
        ]

        if self._chroma_collection is not None:
            self._chroma_collection.upsert(
                ids=ids,
                documents=texts,
                metadatas=metadatas,
                embeddings=embeddings,
            )
        else:
            for cid, txt, meta, emb in zip(ids, texts, metadatas, embeddings):
                self._records[cid] = {"id": cid, "text": txt, "metadata": meta, "embedding": emb}
            self._save_fallback()

        kg_stats = self.kg.ingest_chunks(chunks)
        return {
            "document_id": document_id,
            "file_name": extracted.file_name,
            "mime_type": extracted.mime_type,
            "file_sha256": file_sha256,
            "size_bytes": len(content),
            "page_count": extracted.page_count,
            "chunk_count": len(chunks),
            "embedding_backend": self.embedder.name,
            "vector_backend": self._backend_name,
            "kg": kg_stats,
        }

    def _fetch_accessible_records(self, *, workspace_id: str, user_id: str) -> list[dict[str, Any]]:
        if self._chroma_collection is not None:
            payload = self._chroma_collection.get(
                where={"workspace_id": workspace_id},
                include=["documents", "metadatas", "embeddings"],
            )
            ids = payload.get("ids") or []
            docs = payload.get("documents") or []
            metas = payload.get("metadatas") or []
            embs = payload.get("embeddings")
            records: list[dict[str, Any]] = []
            for idx, cid in enumerate(ids):
                meta = metas[idx] if idx < len(metas) else {}
                if not self._is_accessible(meta, workspace_id=workspace_id, user_id=user_id):
                    continue
                emb = embs[idx] if embs is not None and idx < len(embs) else None
                records.append({"id": cid, "text": docs[idx], "metadata": meta, "embedding": emb})
            return records

        return [
            rec
            for rec in self._records.values()
            if self._is_accessible(rec["metadata"], workspace_id=workspace_id, user_id=user_id)
        ]

    def list_documents(self, *, workspace_id: str, user_id: str) -> list[dict[str, Any]]:
        docs_by_id: dict[str, dict[str, Any]] = {}
        for rec in self._fetch_accessible_records(workspace_id=workspace_id, user_id=user_id):
            meta = rec["metadata"]
            did = str(meta["document_id"])
            entry = docs_by_id.setdefault(
                did,
                {
                    "document_id": did,
                    "file_name": meta.get("file_name"),
                    "visibility": meta.get("visibility"),
                    "owner_user_id": meta.get("owner_user_id"),
                    "file_sha256": meta.get("file_sha256"),
                    "chunk_count": 0,
                    "pages": set(),
                },
            )
            entry["chunk_count"] += 1
            entry["pages"].add(int(meta.get("page_number", 1)))
        return [
            {
                "document_id": e["document_id"],
                "file_name": e["file_name"],
                "visibility": e["visibility"],
                "owner_user_id": e["owner_user_id"],
                "file_sha256": e["file_sha256"],
                "chunk_count": e["chunk_count"],
                "page_count": len(e["pages"]),
            }
            for e in docs_by_id.values()
        ]

    def delete_document(self, *, workspace_id: str, document_id: str) -> dict[str, Any]:
        deleted_chunks = 0
        if self._chroma_collection is not None:
            existing = self._chroma_collection.get(
                where={"$and": [{"workspace_id": workspace_id}, {"document_id": document_id}]}
            )
            ids = existing.get("ids") or []
            if ids:
                self._chroma_collection.delete(ids=ids)
                deleted_chunks = len(ids)
        else:
            to_delete = [
                cid
                for cid, rec in self._records.items()
                if rec["metadata"].get("workspace_id") == workspace_id
                and rec["metadata"].get("document_id") == document_id
            ]
            for cid in to_delete:
                self._records.pop(cid, None)
            deleted_chunks = len(to_delete)
            if deleted_chunks:
                self._save_fallback()

        deleted_kg_edges = self.kg.delete_document(workspace_id=workspace_id, document_id=document_id)
        return {
            "document_id": document_id,
            "deleted_chunks": deleted_chunks,
            "deleted_kg_edges": deleted_kg_edges,
        }

    def retrieve(
        self,
        *,
        workspace_id: str,
        user_id: str,
        query: str,
        top_k: int = 5,
        vector_k: int = 10,
        bm25_k: int = 10,
        rrf_k: int = 60,
        quarantine_injections: bool = True,
    ) -> dict[str, Any]:
        """Hybrid retrieval: Vector (ChromaDB/cosine) + BM25 -> RRF -> Rerank -> Context Filter -> Grounded Citations."""
        records = self._fetch_accessible_records(workspace_id=workspace_id, user_id=user_id)
        if not records:
            return {
                "query": query,
                "vector_backend": self._backend_name,
                "total_accessible_chunks": 0,
                "quarantined_chunks": 0,
                "results": [],
                "citations": [],
            }

        by_id = {r["id"]: r for r in records}
        q_vec = self.embedder.embed_query(query)

        # 1. Vector ranking (strictly over accessible records)
        vector_scores: list[tuple[str, float]] = []
        if self._chroma_collection is not None:
            res = self._chroma_collection.query(
                query_embeddings=[q_vec],
                n_results=min(max(1, vector_k), len(records)),
                where={"workspace_id": workspace_id},
                include=["distances", "metadatas"],
            )
            q_ids = (res.get("ids") or [[]])[0]
            q_dists = (res.get("distances") or [[]])[0]
            q_metas = (res.get("metadatas") or [[]])[0]
            for cid, dist, meta in zip(q_ids, q_dists, q_metas):
                if self._is_accessible(meta, workspace_id=workspace_id, user_id=user_id):
                    vector_scores.append((cid, round(1.0 - float(dist), 4)))
        else:
            for rec in records:
                sim = _cosine_similarity(q_vec, rec["embedding"])
                vector_scores.append((rec["id"], round(sim, 4)))
            vector_scores.sort(key=lambda item: -item[1])
            vector_scores = vector_scores[: max(1, vector_k)]

        # 2. BM25 lexical ranking
        bm25_idx = BM25Index([r["text"] for r in records])
        bm25_scores = [
            (records[pos]["id"], round(score, 4))
            for pos, score in bm25_idx.rank(query, top_k=bm25_k)
        ]

        # 3. Reciprocal Rank Fusion
        fused_map = reciprocal_rank_fusion(vector_scores, bm25_scores, rrf_k=rrf_k)
        candidates: list[dict[str, Any]] = []
        for cid, scores in fused_map.items():
            rec = by_id[cid]
            meta = rec["metadata"]
            candidates.append(
                {
                    "chunk_id": cid,
                    "document_id": meta["document_id"],
                    "file_name": meta["file_name"],
                    "page_number": int(meta["page_number"]),
                    "chunk_index": int(meta["chunk_index"]),
                    "visibility": meta["visibility"],
                    "text": rec["text"],
                    "vector_score": scores["vector"],
                    "bm25_score": scores["bm25"],
                    "rrf_score": round(scores["fused"], 6),
                }
            )

        # 4. Rerank & filter context (including prompt-injection quarantine)
        selected, quarantined = rerank_and_filter(
            query,
            candidates,
            top_k=top_k,
            quarantine_injections=quarantine_injections,
        )

        # 5. Build grounded citations strictly from returned chunks (never fabricated!)
        citations = [
            {
                "document_id": c["document_id"],
                "file_name": c["file_name"],
                "page_number": c["page_number"],
                "chunk_id": c["chunk_id"],
                "source": f"{c['file_name']}#page={c['page_number']}",
                "snippet": c["text"][:240],
            }
            for c in selected
        ]

        return {
            "query": query,
            "vector_backend": self._backend_name,
            "total_accessible_chunks": len(records),
            "quarantined_chunks": quarantined,
            "results": selected,
            "citations": citations,
        }
