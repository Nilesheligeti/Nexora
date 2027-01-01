"""AgentForge AI Execution Engine internal FastAPI runtime."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Any

from agentforge_common.errors import problem_response
from agentforge_common.internal_auth import InternalTokenError, verify_internal_token
from agentforge_common.logging import configure_logging, get_logger, set_correlation_id
from agentforge_common.redis_client import ResilientRedisClient
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.config import EngineSettings, get_settings
from app.db import CheckpointDatabaseStatus
from app.engine.checkpointer import open_checkpointer
from app.engine.graph import ExecutionEngine
from app.engine.orchestration import (
    WorkflowDefinition,
    validate_workflow_definition,
)
from app.engine.registry import build_default_registry
from app.llm import (
    ChatMessage,
    LLMAuthError,
    LLMProviderError,
    LLMRateLimitError,
    LLMTimeoutError,
    ProviderName,
    UnifiedLLMGateway,
)
from app.providers import build_provider_summary
from app.mcp import (
    ApprovalConflictError,
    ApprovalExpiredError,
    ApprovalStore,
    MCPClientManager,
    MCPServerConfig,
    ToolRegistry,
    register_builtin_tools,
)
from app.retrieval import HybridRAGStore, UnsupportedDocumentError, build_embedder

logger = get_logger("agentforge.ai_engine")

_PUBLIC_PATHS = {"/healthz"}


class RunInvokeRequest(BaseModel):
    run_id: str | None = None
    thread_id: str | None = None
    workspace_id: str = "default"
    user_id: str = "anonymous"
    input_query: str = Field(min_length=1, max_length=20_000)
    agent_id: str | None = None
    max_iterations: int = Field(default=5, ge=1, le=12)
    shared_context: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)


class ResumeRunRequest(BaseModel):
    approval_id: str | None = None
    action: str = "approve"
    reason: str = ""
    edited_payload: dict[str, Any] | None = None


class ProviderOverrideRequest(BaseModel):
    api_key: str | None = None
    base_url: str | None = None


class LLMGenerateRequest(BaseModel):
    messages: list[ChatMessage]
    provider: ProviderName | None = None
    model: str | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1, le=200_000)


class DocumentSearchRequest(BaseModel):
    workspace_id: str = "default"
    user_id: str = "anonymous"
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=20)


class KGRetrieveRequest(BaseModel):
    workspace_id: str = "default"
    user_id: str = "anonymous"
    query: str = Field(min_length=1, max_length=4000)
    limit: int = Field(default=8, ge=1, le=50)


class ToolExecuteRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    workspace_id: str = "default"
    user_id: str = "anonymous"
    allowed_tools: list[str] | None = None
    approved: bool = False


class ApprovalDecideRequest(BaseModel):
    action: str  # approve | reject
    decided_by: str = "reviewer"
    reason: str = ""


def create_app(
    settings: EngineSettings | None = None,
    *,
    in_memory_checkpoints: bool = False,
    llm_gateway: UnifiedLLMGateway | None = None,
    rag_store: HybridRAGStore | None = None,
    tool_registry: ToolRegistry | None = None,
    mcp_manager: MCPClientManager | None = None,
    approval_store: ApprovalStore | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging("agentforge-ai-engine", level=cfg.log_level, json_output=cfg.log_json)

    db_status = CheckpointDatabaseStatus(cfg)
    redis_client = ResilientRedisClient(
        cfg.redis_url,
        enabled=cfg.cache_use_redis,
        connect_timeout_seconds=cfg.redis_connect_timeout_seconds,
        socket_timeout_seconds=cfg.redis_socket_timeout_seconds,
        circuit_reset_seconds=cfg.redis_circuit_reset_seconds,
    )
    gateway = llm_gateway or UnifiedLLMGateway(cfg)
    registry = build_default_registry(llm_gateway=gateway, enable_public_web=(cfg.app_env != "test"))
    doc_store = rag_store or HybridRAGStore(
        persist_dir=cfg.rag_persist_dir,
        embedder=build_embedder(cfg.rag_embedding_backend),
    )
    tools = tool_registry or register_builtin_tools(
        ToolRegistry(), rag_store=doc_store, file_sandbox_root="data/sandbox"
    )
    mcp = mcp_manager or MCPClientManager(tools)
    approvals = approval_store or ApprovalStore("data/approvals/approvals.json")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("Starting AgentForge AI Engine", extra={"fields": {"env": cfg.app_env}})
        app.state.settings = cfg
        app.state.db = db_status
        app.state.redis = redis_client
        app.state.registry = registry
        app.state.llm_gateway = gateway
        app.state.rag_store = doc_store
        app.state.tool_registry = tools
        app.state.mcp_manager = mcp
        app.state.approval_store = approvals
        app.state.cancelled_runs = set()

        async with open_checkpointer(
            database_url=cfg.database_url,
            sqlite_path=cfg.checkpoint_sqlite_path,
            in_memory=in_memory_checkpoints,
        ) as (saver, backend_label):
            app.state.checkpoint_backend = backend_label
            app.state.engine = ExecutionEngine(
                registry=registry,
                checkpointer=saver,
                tool_registry=tools,
                approval_store=approvals,
            )
            logger.info("LangGraph ExecutionEngine ready", extra={"fields": {"checkpointer": backend_label}})
            try:
                yield
            finally:
                redis_client.close()
                logger.info("Stopped AgentForge AI Engine")

    app = FastAPI(
        title="AgentForge AI Execution Engine",
        version="0.2.0",
        description="Internal-only LangGraph multi-agent orchestration runtime for AgentForge.",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def correlation_and_internal_auth_middleware(request: Request, call_next):
        cid = request.headers.get("X-Correlation-ID") or f"eng_{uuid.uuid4().hex[:16]}"
        set_correlation_id(cid)

        if request.url.path not in _PUBLIC_PATHS:
            auth_header = request.headers.get("Authorization", "")
            token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
            try:
                claims = verify_internal_token(token, cfg.internal_service_secret)
                request.state.internal_claims = claims
            except InternalTokenError as exc:
                logger.warning("Rejected internal request to %s: %s", request.url.path, exc)
                response = JSONResponse(
                    status_code=401,
                    media_type="application/problem+json",
                    content=problem_response(
                        status=401,
                        title="Unauthorized internal request",
                        detail="A valid internal service JWT is required.",
                        error_code="INTERNAL_AUTH_REQUIRED",
                    ),
                )
                response.headers["X-Correlation-ID"] = cid
                return response

        response = await call_next(request)
        response.headers["X-Correlation-ID"] = cid
        return response

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "agentforge-ai-engine", "version": "0.2.0"}

    @app.get("/internal/v1/healthz", tags=["internal"])
    async def internal_healthz() -> dict:
        db_check = await app.state.db.ping_status()
        redis_check = app.state.redis.ping_status()
        return {
            "status": "ok",
            "service": "agentforge-ai-engine",
            "version": "0.2.0",
            "checkpointer": app.state.checkpoint_backend,
            "checks": {
                "postgres": db_check,
                "redis": redis_check,
            },
        }

    @app.get("/internal/v1/capabilities", tags=["internal"])
    async def internal_capabilities() -> dict:
        return {
            "service": "agentforge-ai-engine",
            "version": "0.2.0",
            "checkpointer": app.state.checkpoint_backend,
            "safety_fail_closed": cfg.safety_fail_closed,
            "grounding_verification_enabled": cfg.grounding_verification_enabled,
            "langsmith_tracing": cfg.langsmith_tracing,
            "registered_agents": app.state.registry.describe_for_supervisor(),
            **build_provider_summary(cfg),
        }

    @app.get("/internal/v1/agents", tags=["internal"])
    async def list_registered_agents() -> dict:
        return {
            "agents": [spec.model_dump() for spec in app.state.registry.list_specs(enabled_only=False)]
        }

    @app.get("/internal/v1/providers", tags=["internal-llm"])
    async def list_llm_providers(probe_ollama: bool = True) -> dict:
        return await app.state.llm_gateway.list_providers(probe_ollama=probe_ollama)

    @app.post("/internal/v1/providers/{provider}/models", tags=["internal-llm"])
    async def discover_provider_models(
        provider: ProviderName,
        payload: ProviderOverrideRequest | None = None,
    ) -> dict:
        opts = payload or ProviderOverrideRequest()
        try:
            models = await app.state.llm_gateway.discover_models(
                provider, api_key=opts.api_key, base_url=opts.base_url
            )
            return {"provider": provider, "models": [m.model_dump() for m in models]}
        except LLMAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except LLMRateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except LLMTimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except LLMProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/internal/v1/providers/{provider}/test", tags=["internal-llm"])
    async def test_llm_provider(
        provider: ProviderName,
        payload: ProviderOverrideRequest | None = None,
    ) -> dict:
        opts = payload or ProviderOverrideRequest()
        health = await app.state.llm_gateway.test_provider(
            provider, api_key=opts.api_key, base_url=opts.base_url
        )
        return health.model_dump()

    @app.post("/internal/v1/llm/generate", tags=["internal-llm"])
    async def llm_generate(payload: LLMGenerateRequest) -> dict:
        try:
            resp = await app.state.llm_gateway.generate(
                payload.messages,
                provider=payload.provider,
                model=payload.model,
                temperature=payload.temperature,
                max_tokens=payload.max_tokens,
            )
            return resp.model_dump()
        except LLMAuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except LLMRateLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except LLMTimeoutError as exc:
            raise HTTPException(status_code=504, detail=str(exc)) from exc
        except LLMProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/internal/v1/tools", tags=["internal-mcp"])
    async def list_tools() -> dict:
        return {"tools": [t.model_dump() for t in app.state.tool_registry.list_tools()]}

    @app.post("/internal/v1/mcp/servers", tags=["internal-mcp"])
    async def register_mcp_server(cfg_in: MCPServerConfig) -> dict:
        try:
            saved = app.state.mcp_manager.register_server(cfg_in)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return saved.model_dump(exclude={"headers"})

    @app.get("/internal/v1/mcp/servers", tags=["internal-mcp"])
    async def list_mcp_servers() -> dict:
        return {"servers": app.state.mcp_manager.list_servers()}

    @app.post("/internal/v1/mcp/servers/{server_id}/discover", tags=["internal-mcp"])
    async def discover_mcp_tools(server_id: str) -> dict:
        try:
            tools_found = await app.state.mcp_manager.discover_and_register(server_id)
            return {"server_id": server_id, "tools": [t.model_dump() for t in tools_found]}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"MCP discovery failed: {exc}") from exc

    @app.post("/internal/v1/tools/{tool_name}/execute", tags=["internal-mcp"])
    async def execute_tool(tool_name: str, payload: ToolExecuteRequest) -> dict:
        res = await app.state.tool_registry.execute(
            tool_name,
            payload.arguments,
            context={"workspace_id": payload.workspace_id, "user_id": payload.user_id},
            allowed_tools=payload.allowed_tools,
            approved=payload.approved,
        )
        if res.blocked_reason == "permission":
            raise HTTPException(status_code=403, detail=res.error or "Permission denied.")
        if res.blocked_reason == "approval":
            raise HTTPException(status_code=409, detail=res.error or "Human approval required.")
        if res.error_code == "TOOL_NOT_FOUND":
            raise HTTPException(status_code=404, detail=res.error or "Tool not found.")
        return res.model_dump()

    @app.get("/internal/v1/approvals", tags=["internal-hitl"])
    async def list_approvals(status: str = "PENDING", workspace_id: str | None = None) -> dict:
        items = app.state.approval_store.list_requests(status=status, workspace_id=workspace_id)
        return {"approvals": [i.model_dump() for i in items]}

    @app.post("/internal/v1/approvals/{approval_id}/decide", tags=["internal-hitl"])
    async def decide_approval(approval_id: str, payload: ApprovalDecideRequest) -> dict:
        try:
            rec = app.state.approval_store.decide(
                approval_id,
                action=payload.action,
                decided_by=payload.decided_by,
                reason=payload.reason,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ApprovalExpiredError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        except ApprovalConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        resumed = await app.state.engine.resume(
            run_id=rec.run_id,
            decision={
                "approval_id": rec.approval_id,
                "action": "approve" if rec.status == "APPROVED" else "reject",
                "reason": rec.reason,
            },
        )
        return {
            "approval": rec.model_dump(),
            "run_status": resumed.get("status", "COMPLETED"),
            "final_response": resumed.get("final_response", ""),
            "artifacts": resumed.get("artifacts", []),
        }

    @app.post("/internal/v1/documents/upload", tags=["internal-rag"])
    async def upload_document(
        file: UploadFile = File(...),
        workspace_id: str = Form("default"),
        owner_user_id: str = Form("anonymous"),
        visibility: str = Form("private"),
        document_id: str | None = Form(None),
    ) -> dict:
        from pathlib import Path

        if visibility not in {"private", "workspace"}:
            raise HTTPException(status_code=400, detail="visibility must be 'private' or 'workspace'.")
        max_bytes = 10_485_760
        raw = await file.read(max_bytes + 1)
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        if len(raw) > max_bytes:
            raise HTTPException(status_code=413, detail=f"File exceeds maximum allowed size ({max_bytes} bytes).")
        safe_name = Path(file.filename or "upload.txt").name
        doc_id = document_id or str(uuid.uuid4())
        try:
            return app.state.rag_store.ingest_file(
                document_id=doc_id,
                workspace_id=workspace_id,
                owner_user_id=owner_user_id,
                file_name=safe_name,
                content=raw,
                visibility=visibility,
            )
        except UnsupportedDocumentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/internal/v1/documents", tags=["internal-rag"])
    async def list_documents(workspace_id: str = "default", user_id: str = "anonymous") -> dict:
        docs = app.state.rag_store.list_documents(workspace_id=workspace_id, user_id=user_id)
        return {
            "vector_backend": app.state.rag_store.backend,
            "documents": docs,
        }

    @app.post("/internal/v1/documents/search", tags=["internal-rag"])
    async def search_documents(payload: DocumentSearchRequest) -> dict:
        return app.state.rag_store.retrieve(
            workspace_id=payload.workspace_id,
            user_id=payload.user_id,
            query=payload.query,
            top_k=payload.top_k,
        )

    @app.delete("/internal/v1/documents/{document_id}", tags=["internal-rag"])
    async def delete_document(document_id: str, workspace_id: str = "default") -> dict:
        return app.state.rag_store.delete_document(workspace_id=workspace_id, document_id=document_id)

    @app.get("/internal/v1/kg/entities", tags=["internal-kg"])
    async def kg_search_entities(
        q: str = "",
        workspace_id: str = "default",
        user_id: str = "anonymous",
        limit: int = 20,
    ) -> dict:
        return {
            "entities": app.state.rag_store.kg.search_entities(
                workspace_id=workspace_id, user_id=user_id, query=q, limit=limit
            )
        }

    @app.get("/internal/v1/kg/traverse", tags=["internal-kg"])
    async def kg_traverse(
        entity: str,
        workspace_id: str = "default",
        user_id: str = "anonymous",
        max_hops: int = 2,
    ) -> dict:
        return app.state.rag_store.kg.traverse(
            workspace_id=workspace_id, user_id=user_id, entity=entity, max_hops=max(1, min(max_hops, 4))
        )

    @app.get("/internal/v1/kg/path", tags=["internal-kg"])
    async def kg_multi_hop_path(
        source: str,
        target: str,
        workspace_id: str = "default",
        user_id: str = "anonymous",
    ) -> dict:
        return app.state.rag_store.kg.multi_hop_path(
            workspace_id=workspace_id, user_id=user_id, source_entity=source, target_entity=target
        )

    @app.post("/internal/v1/kg/retrieve", tags=["internal-kg"])
    async def kg_retrieve(payload: KGRetrieveRequest) -> dict:
        return app.state.rag_store.kg.retrieve(
            workspace_id=payload.workspace_id, user_id=payload.user_id, query=payload.query, limit=payload.limit
        )

    @app.get("/internal/v1/kg/graph", tags=["internal-kg"])
    async def kg_visualization_data(workspace_id: str = "default", user_id: str = "anonymous") -> dict:
        return app.state.rag_store.kg.export_visualization(workspace_id=workspace_id, user_id=user_id)

    @app.post("/internal/v1/workflows/validate", tags=["internal"])
    async def validate_workflow(definition: WorkflowDefinition) -> dict:
        registered = {s.agent_id for s in app.state.registry.list_specs(enabled_only=True)}
        report = validate_workflow_definition(definition, registered_agent_ids=registered)
        return {
            "valid": report.valid,
            "errors": report.errors,
            "warnings": report.warnings,
            "topological_waves": report.topological_waves,
        }

    @app.post("/internal/v1/runs", tags=["internal"])
    async def invoke_run(payload: RunInvokeRequest) -> dict:
        run_id = payload.run_id or str(uuid.uuid4())
        thread_id = payload.thread_id or run_id
        context = dict(payload.shared_context)
        context.setdefault("workspace_id", payload.workspace_id)
        context.setdefault("user_id", payload.user_id)

        opts = payload.options or {}
        for key in (
            "documents",
            "history",
            "require_web_approval",
            "hierarchical_teams",
            "skip_llm",
        ):
            if key in opts and key not in context:
                context[key] = opts[key]
        if opts.get("provider") and "llm_provider" not in context:
            context["llm_provider"] = str(opts["provider"])
        if opts.get("model") and "llm_model" not in context:
            context["llm_model"] = str(opts["model"])
        if opts.get("auto_approve_web") is True and "require_web_approval" not in context:
            context["require_web_approval"] = False

        # Auto-hydrate real HybridRAGStore chunks when caller did not supply inline documents
        if "documents" not in context and app.state.rag_store is not None:
            try:
                retrieved = app.state.rag_store.retrieve(
                    workspace_id=payload.workspace_id,
                    user_id=payload.user_id,
                    query=payload.input_query,
                    top_k=5,
                )
                hits = retrieved.get("results") or []
                if hits:
                    context["documents"] = [
                        {
                            "title": h.get("file_name") or h.get("document_id") or "Document",
                            "source": h.get("file_name") or h.get("document_id") or "unknown",
                            "content": h.get("text") or h.get("content") or "",
                            "visibility": h.get("visibility", "workspace"),
                            "owner_user_id": h.get("owner_user_id", ""),
                        }
                        for h in hits
                        if (h.get("text") or h.get("content"))
                    ]
            except Exception as exc:
                logger.debug("Auto RAG hydration skipped: %s", type(exc).__name__)

        result = await app.state.engine.invoke(
            run_id=run_id,
            query=payload.input_query,
            workspace_id=payload.workspace_id,
            user_id=payload.user_id,
            thread_id=thread_id,
            pinned_agent_id=payload.agent_id if payload.agent_id and app.state.registry.has(payload.agent_id) else None,
            shared_context=context,
            max_iterations=payload.max_iterations,
        )
        return {
            "run_id": run_id,
            "thread_id": thread_id,
            "status": result.get("status", "COMPLETED"),
            "intent": result.get("intent"),
            "execution_mode": result.get("execution_mode"),
            "final_response": result.get("final_response", ""),
            "interrupt_payload": result.get("interrupt_payload"),
            "verification_report": result.get("verification_report", {}),
            "artifacts": result.get("artifacts", []),
            "errors": result.get("errors", []),
            "trace_steps": result.get("trace_steps", []),
            "checkpointer": app.state.checkpoint_backend,
        }

    @app.get("/internal/v1/runs/{run_id}/events", tags=["internal"])
    async def stream_run_events(run_id: str, request: Request, after_seq: int = 0):
        header_id = request.headers.get("Last-Event-ID", "").strip()
        start_seq = int(header_id) if header_id.isdigit() else after_seq

        async def _event_stream():
            async for ev in app.state.engine.event_bus.subscribe(run_id, after_seq=start_seq):
                yield ev.to_sse()

        return StreamingResponse(_event_stream(), media_type="text/event-stream")

    @app.get("/internal/v1/runs/{run_id}", tags=["internal"])
    async def get_run_state(run_id: str) -> dict:
        snapshot = await app.state.engine.get_checkpoint_state(run_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"No persisted checkpoint found for run '{run_id}'.")
        values = snapshot["values"]
        return {
            "run_id": run_id,
            "checkpoint_id": snapshot["checkpoint_id"],
            "next_nodes": snapshot["next"],
            "status": values.get("status"),
            "intent": values.get("intent"),
            "execution_mode": values.get("execution_mode"),
            "completed_task_ids": values.get("completed_task_ids", []),
            "final_response": values.get("final_response", ""),
            "verification_report": values.get("verification_report", {}),
            "artifacts": values.get("artifacts", []),
            "errors": values.get("errors", []),
            "trace_steps": values.get("trace_steps", []),
        }

    @app.post("/internal/v1/runs/{run_id}/cancel", tags=["internal"])
    async def cancel_run(run_id: str) -> dict:
        app.state.cancelled_runs.add(run_id)
        app.state.engine.cancel(run_id)
        return {"run_id": run_id, "status": "cancellation_requested"}

    @app.post("/internal/v1/runs/{run_id}/resume", tags=["internal"])
    async def resume_run(run_id: str, payload: ResumeRunRequest) -> dict:
        snapshot = await app.state.engine.get_checkpoint_state(run_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"No persisted checkpoint found for run '{run_id}'.")
        resumed = await app.state.engine.resume(
            run_id=run_id,
            decision={
                "approval_id": payload.approval_id,
                "action": payload.action,
                "reason": payload.reason,
                "edited_payload": payload.edited_payload,
            },
        )
        return {
            "run_id": run_id,
            "status": resumed.get("status", "COMPLETED"),
            "final_response": resumed.get("final_response", ""),
            "interrupt_payload": resumed.get("interrupt_payload"),
            "verification_report": resumed.get("verification_report", {}),
            "artifacts": resumed.get("artifacts", []),
            "errors": resumed.get("errors", []),
            "trace_steps": resumed.get("trace_steps", []),
        }

    return app


app = create_app()
