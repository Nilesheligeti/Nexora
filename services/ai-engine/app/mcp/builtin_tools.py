"""Built-in tools: calculator, web_search, document_search, and sandboxed file_ops."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from app.engine.specialized_agents import evaluate_math_query
from app.mcp.registry import ToolRegistry
from app.mcp.types import ToolDefinition
from app.retrieval.rag_store import HybridRAGStore

WebSearchFn = Callable[[str, int], Awaitable[list[dict[str, Any]]]]


def _resolve_sandboxed_path(root: Path, rel_path: str) -> Path:
    root_resolved = root.resolve()
    target = (root_resolved / rel_path).resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise ValueError("Path escapes approved sandbox directory.")
    return target


def register_builtin_tools(
    registry: ToolRegistry,
    *,
    rag_store: HybridRAGStore | None = None,
    file_sandbox_root: str | Path = "data/sandbox",
    web_search_fn: WebSearchFn | None = None,
) -> ToolRegistry:
    """Register the 4 built-in AgentForge tools with explicit risk & approval policies."""
    sandbox = Path(file_sandbox_root)
    sandbox.mkdir(parents=True, exist_ok=True)

    # 1. Calculator (safe AST math — low risk, no approval needed)
    async def _calculator(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        expression = str(args.get("expression") or "").strip()
        if not expression:
            raise ValueError("Argument 'expression' is required.")
        expr, val = evaluate_math_query(expression)
        return {"expression": expr, "result": int(val) if float(val).is_integer() else val}

    registry.register(
        ToolDefinition(
            name="calculator",
            description="Safely evaluates arithmetic and percentage expressions via AST parsing.",
            input_schema={
                "type": "object",
                "properties": {"expression": {"type": "string"}},
                "required": ["expression"],
            },
            source="builtin",
            risk_level="low",
            requires_approval=False,
            timeout_seconds=5.0,
        ),
        _calculator,
    )

    # 2. Web Search (medium risk — approval required by default!)
    async def _web_search(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        max_results = max(1, min(int(args.get("max_results", 5)), 10))
        if not query:
            raise ValueError("Argument 'query' is required.")
        if web_search_fn is not None:
            results = await web_search_fn(query, max_results)
            return {"query": query, "provider": "custom", "results": results}
        tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
        if not tavily_key:
            return {
                "query": query,
                "provider": "none",
                "status": "unavailable",
                "results": [],
                "message": "TAVILY_API_KEY is not configured.",
            }
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                "https://api.tavily.com/search",
                json={"api_key": tavily_key, "query": query, "max_results": max_results},
            )
            resp.raise_for_status()
            data = resp.json()
        return {
            "query": query,
            "provider": "tavily",
            "results": [
                {
                    "title": r.get("title"),
                    "url": r.get("url"),
                    "snippet": str(r.get("content") or "")[:320],
                }
                for r in (data.get("results") or [])
            ],
        }

    registry.register(
        ToolDefinition(
            name="web_search",
            description="Searches the live web for up-to-date information (requires approval).",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["query"],
            },
            source="builtin",
            risk_level="medium",
            requires_approval=True,
            timeout_seconds=15.0,
        ),
        _web_search,
    )

    # 3. Document Search (low risk — workspace & user isolated!)
    async def _document_search(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        top_k = max(1, min(int(args.get("top_k", 5)), 15))
        if not query:
            raise ValueError("Argument 'query' is required.")
        if rag_store is None:
            return {"query": query, "results": [], "citations": [], "message": "RAG store not configured."}
        workspace_id = str(ctx.get("workspace_id") or args.get("workspace_id") or "default")
        user_id = str(ctx.get("user_id") or args.get("user_id") or "anonymous")
        return rag_store.retrieve(workspace_id=workspace_id, user_id=user_id, query=query, top_k=top_k)

    registry.register(
        ToolDefinition(
            name="document_search",
            description="Searches accessible workspace & user documents using hybrid RAG with citations.",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}, "top_k": {"type": "integer"}},
                "required": ["query"],
            },
            source="builtin",
            risk_level="low",
            requires_approval=False,
            timeout_seconds=10.0,
        ),
        _document_search,
    )

    # 4. Approved File Operations (high risk — strictly sandboxed + approval required!)
    async def _file_ops(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        op = str(args.get("operation") or "").strip().lower()
        rel_path = str(args.get("path") or ".").strip()
        target = _resolve_sandboxed_path(sandbox, rel_path)

        if op == "list":
            if not target.exists():
                return {"operation": "list", "path": rel_path, "entries": []}
            entries = sorted(p.name for p in target.iterdir())
            return {"operation": "list", "path": rel_path, "entries": entries}
        if op == "read":
            if not target.is_file():
                raise FileNotFoundError(f"File not found: {rel_path}")
            return {"operation": "read", "path": rel_path, "content": target.read_text(encoding="utf-8")}
        if op == "write":
            content = str(args.get("content") or "")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {"operation": "write", "path": rel_path, "bytes_written": len(content.encode("utf-8"))}
        raise ValueError(f"Unsupported file operation '{op}'. Allowed: list, read, write.")

    registry.register(
        ToolDefinition(
            name="file_ops",
            description="Sandboxed list/read/write file operations inside approved workspace root (requires approval).",
            input_schema={
                "type": "object",
                "properties": {
                    "operation": {"type": "string", "enum": ["list", "read", "write"]},
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["operation", "path"],
            },
            source="builtin",
            risk_level="high",
            requires_approval=True,
            timeout_seconds=10.0,
        ),
        _file_ops,
    )

    return registry
