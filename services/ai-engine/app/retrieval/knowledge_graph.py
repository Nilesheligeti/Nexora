"""Persistent NetworkX Knowledge Graph store with workspace/user isolation, traversal, multi-hop, and viz export."""

from __future__ import annotations

import json
import re
from collections import deque
from pathlib import Path
from typing import Any

import networkx as nx

from app.retrieval.chunker import DocumentChunk

_PREDICATES = (
    "depends on|integrates with|connects to|routes to|communicates with|"
    "uses|calls|manages|includes|replaces|requires|stores|authenticates|validates|emits|reads|writes|is"
)
_RELATION_RE = re.compile(
    rf"\b(?P<subject>[A-Z][A-Za-z0-9_.-]*(?:\s+[A-Z][A-Za-z0-9_.-]*){{0,2}})\s+"
    rf"(?P<predicate>{_PREDICATES})\s+"
    rf"(?P<object>(?:the\s+|a\s+|an\s+)?[A-Za-z0-9_.-]+(?:\s+[A-Za-z0-9_.-]+){{0,2}})",
    re.I,
)
_STOP_OBJECTS = {"the", "a", "an", "to", "for", "of", "in", "on", "with", "and", "or", "by", "that", "this"}
_OBJ_CLAUSE_STOP_RE = re.compile(
    r"\s+(?:for|with|from|in|on|at|by|as|when|where|that|which|because|and|or)\b.*$",
    re.I,
)


def _norm(value: str) -> str:
    cleaned = _OBJ_CLAUSE_STOP_RE.sub("", value.strip(" ,:;\"'()[]"))
    cleaned = re.sub(r"^(?:the|a|an)\s+", "", cleaned, flags=re.I)
    return re.sub(r"\s+", " ", cleaned).lower().strip()


def extract_triples(text: str) -> list[tuple[str, str, str]]:
    """Extract factual (subject, predicate, object) triples sentence-by-sentence (never crosses boundaries)."""
    triples: list[tuple[str, str, str]] = []
    for sentence in re.split(r"[.!?\n;]+", text or ""):
        sent = sentence.strip()
        if len(sent) < 6:
            continue
        for match in _RELATION_RE.finditer(sent):
            subj = _norm(match.group("subject"))
            pred = re.sub(r"\s+", "_", match.group("predicate").strip().lower())
            obj = _norm(match.group("object"))
            if not subj or not obj or subj == obj:
                continue
            if subj in _STOP_OBJECTS or obj in _STOP_OBJECTS or len(obj) < 2 or len(subj) < 2:
                continue
            triples.append((subj, pred, obj))
    return triples


class NetworkXKnowledgeGraph:
    """Persistent per-workspace/per-user MultiDiGraph backed by NetworkX + JSON file."""

    def __init__(self, persist_path: str | Path = "data/kg/knowledge_graph.json") -> None:
        self.persist_path = Path(persist_path)
        self.graph = nx.MultiDiGraph()
        self._load()

    def _load(self) -> None:
        if not self.persist_path.exists():
            return
        try:
            raw = json.loads(self.persist_path.read_text(encoding="utf-8"))
            for node in raw.get("nodes") or []:
                self.graph.add_node(node["id"], **node.get("attrs", {}))
            for edge in raw.get("edges") or []:
                self.graph.add_edge(edge["source"], edge["target"], key=edge["key"], **edge.get("attrs", {}))
        except Exception:
            self.graph = nx.MultiDiGraph()

    def _save(self) -> None:
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "nodes": [{"id": nid, "attrs": attrs} for nid, attrs in self.graph.nodes(data=True)],
            "edges": [
                {"source": u, "target": v, "key": k, "attrs": attrs}
                for u, v, k, attrs in self.graph.edges(keys=True, data=True)
            ],
        }
        self.persist_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _edge_visible(
        self, attrs: dict[str, Any], *, workspace_id: str, user_id: str
    ) -> bool:
        if attrs.get("workspace_id") != workspace_id:
            return False
        if attrs.get("visibility") == "workspace":
            return True
        return str(attrs.get("owner_user_id") or "") == user_id

    def ingest_chunks(self, chunks: list[DocumentChunk]) -> dict[str, int]:
        added_edges = 0
        entities: set[str] = set()
        for chunk in chunks:
            triples = extract_triples(chunk.text)
            for subj, pred, obj in triples:
                s_node = f"{chunk.workspace_id}::{subj}"
                o_node = f"{chunk.workspace_id}::{obj}"
                for nid, label in ((s_node, subj), (o_node, obj)):
                    if not self.graph.has_node(nid):
                        self.graph.add_node(nid, label=label, workspace_id=chunk.workspace_id, frequency=0)
                    self.graph.nodes[nid]["frequency"] = int(self.graph.nodes[nid].get("frequency", 0)) + 1
                edge_key = f"{chunk.document_id}:{chunk.page_number}:{pred}"
                self.graph.add_edge(
                    s_node,
                    o_node,
                    key=edge_key,
                    predicate=pred,
                    workspace_id=chunk.workspace_id,
                    owner_user_id=chunk.owner_user_id,
                    visibility=chunk.visibility,
                    document_id=chunk.document_id,
                    file_name=chunk.file_name,
                    page_number=chunk.page_number,
                    evidence=chunk.text[:240],
                )
                entities.update((subj, obj))
                added_edges += 1
        if added_edges:
            self._save()
        return {"entities_touched": len(entities), "edges_added": added_edges}

    def delete_document(self, *, workspace_id: str, document_id: str) -> int:
        to_remove = [
            (u, v, k)
            for u, v, k, attrs in self.graph.edges(keys=True, data=True)
            if attrs.get("workspace_id") == workspace_id and attrs.get("document_id") == document_id
        ]
        for u, v, k in to_remove:
            self.graph.remove_edge(u, v, key=k)
        orphans = [
            nid
            for nid, attrs in self.graph.nodes(data=True)
            if attrs.get("workspace_id") == workspace_id and self.graph.degree(nid) == 0
        ]
        for nid in orphans:
            self.graph.remove_node(nid)
        if to_remove:
            self._save()
        return len(to_remove)

    def _filtered_subgraph(self, *, workspace_id: str, user_id: str) -> nx.MultiDiGraph:
        sub = nx.MultiDiGraph()
        for u, v, k, attrs in self.graph.edges(keys=True, data=True):
            if not self._edge_visible(attrs, workspace_id=workspace_id, user_id=user_id):
                continue
            for nid in (u, v):
                if not sub.has_node(nid):
                    sub.add_node(nid, **self.graph.nodes[nid])
            sub.add_edge(u, v, key=k, **attrs)
        return sub

    def search_entities(self, *, workspace_id: str, user_id: str, query: str, limit: int = 20) -> list[dict[str, Any]]:
        sub = self._filtered_subgraph(workspace_id=workspace_id, user_id=user_id)
        q = (query or "").strip().lower()
        results: list[dict[str, Any]] = []
        for nid, attrs in sub.nodes(data=True):
            label = str(attrs.get("label") or nid)
            if not q or q in label:
                results.append(
                    {
                        "id": nid,
                        "label": label,
                        "degree": sub.degree(nid),
                        "frequency": int(attrs.get("frequency", 1)),
                    }
                )
        results.sort(key=lambda item: (-item["degree"], -item["frequency"], item["label"]))
        return results[: max(1, limit)]

    def traverse(
        self, *, workspace_id: str, user_id: str, entity: str, max_hops: int = 2
    ) -> dict[str, Any]:
        sub = self._filtered_subgraph(workspace_id=workspace_id, user_id=user_id)
        start = f"{workspace_id}::{_norm(entity)}"
        if not sub.has_node(start):
            return {"entity": entity, "found": False, "edges": [], "reachable_entities": []}

        undirected = sub.to_undirected()
        visited: dict[str, int] = {start: 0}
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            if visited[cur] >= max_hops:
                continue
            for nxt in undirected.neighbors(cur):
                if nxt not in visited:
                    visited[nxt] = visited[cur] + 1
                    queue.append(nxt)

        edges: list[dict[str, Any]] = []
        for u, v, _, attrs in sub.edges(keys=True, data=True):
            if u in visited and v in visited:
                edges.append(
                    {
                        "source": sub.nodes[u]["label"],
                        "predicate": attrs["predicate"],
                        "target": sub.nodes[v]["label"],
                        "document_id": attrs["document_id"],
                        "file_name": attrs["file_name"],
                        "page_number": attrs["page_number"],
                    }
                )
        return {
            "entity": _norm(entity),
            "found": True,
            "max_hops": max_hops,
            "reachable_entities": sorted(sub.nodes[n]["label"] for n in visited),
            "edges": edges,
        }

    def multi_hop_path(
        self, *, workspace_id: str, user_id: str, source_entity: str, target_entity: str
    ) -> dict[str, Any]:
        sub = self._filtered_subgraph(workspace_id=workspace_id, user_id=user_id)
        src = f"{workspace_id}::{_norm(source_entity)}"
        dst = f"{workspace_id}::{_norm(target_entity)}"
        if not (sub.has_node(src) and sub.has_node(dst)):
            return {"found": False, "path": [], "edges": []}
        try:
            nodes = nx.shortest_path(sub.to_undirected(), src, dst)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return {"found": False, "path": [], "edges": []}

        step_edges: list[dict[str, Any]] = []
        for a, b in zip(nodes, nodes[1:]):
            edge_dict = sub.get_edge_data(a, b) or sub.get_edge_data(b, a) or {}
            first = next(iter(edge_dict.values()), None)
            if first:
                step_edges.append(
                    {
                        "source": sub.nodes[a]["label"],
                        "predicate": first["predicate"],
                        "target": sub.nodes[b]["label"],
                        "file_name": first["file_name"],
                        "page_number": first["page_number"],
                    }
                )
        return {
            "found": True,
            "hops": len(nodes) - 1,
            "path": [sub.nodes[n]["label"] for n in nodes],
            "edges": step_edges,
        }

    def retrieve(self, *, workspace_id: str, user_id: str, query: str, limit: int = 8) -> dict[str, Any]:
        sub = self._filtered_subgraph(workspace_id=workspace_id, user_id=user_id)
        q_lower = (query or "").lower()
        matched_nodes = [
            nid for nid, attrs in sub.nodes(data=True) if attrs.get("label", "") in q_lower
        ]
        paths: list[dict[str, Any]] = []
        if len(matched_nodes) >= 2:
            res = self.multi_hop_path(
                workspace_id=workspace_id,
                user_id=user_id,
                source_entity=sub.nodes[matched_nodes[0]]["label"],
                target_entity=sub.nodes[matched_nodes[1]]["label"],
            )
            if res["found"]:
                paths.append(res)

        edges: list[dict[str, Any]] = []
        for u, v, _, attrs in sub.edges(keys=True, data=True):
            if matched_nodes and u not in matched_nodes and v not in matched_nodes:
                continue
            edges.append(
                {
                    "source": sub.nodes[u]["label"],
                    "predicate": attrs["predicate"],
                    "target": sub.nodes[v]["label"],
                    "file_name": attrs["file_name"],
                    "page_number": attrs["page_number"],
                    "document_id": attrs["document_id"],
                }
            )
        return {
            "matched_entities": [sub.nodes[n]["label"] for n in matched_nodes],
            "paths": paths,
            "relationships": edges[: max(1, limit)],
        }

    def export_visualization(self, *, workspace_id: str, user_id: str) -> dict[str, Any]:
        sub = self._filtered_subgraph(workspace_id=workspace_id, user_id=user_id)
        return {
            "nodes": [
                {
                    "id": attrs["label"],
                    "label": attrs["label"],
                    "degree": sub.degree(nid),
                    "frequency": int(attrs.get("frequency", 1)),
                }
                for nid, attrs in sub.nodes(data=True)
            ],
            "edges": [
                {
                    "source": sub.nodes[u]["label"],
                    "target": sub.nodes[v]["label"],
                    "predicate": attrs["predicate"],
                    "file_name": attrs["file_name"],
                    "page_number": attrs["page_number"],
                    "document_id": attrs["document_id"],
                }
                for u, v, _, attrs in sub.edges(keys=True, data=True)
            ],
        }
