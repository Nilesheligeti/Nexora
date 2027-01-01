"""AgentForge Control Plane FastAPI entrypoint."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

from agentforge_common.errors import problem_response
from agentforge_common.logging import configure_logging, get_logger, set_correlation_id
from agentforge_common.redis_client import ResilientRedisClient
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.ai_client import AIEngineClient
from app.config import ApiSettings, get_settings
from app.db import DatabaseManager
from app.repositories import ConflictError, NotFoundError
from app.routers import agents, approvals, auth, executions, models_mgmt, platform_proxy, workflows

logger = get_logger("agentforge.api")


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging("agentforge-api", level=cfg.log_level, json_output=cfg.log_json)

    db_manager = DatabaseManager(cfg)
    redis_client = ResilientRedisClient(
        cfg.redis_url,
        enabled=cfg.cache_use_redis,
        connect_timeout_seconds=cfg.redis_connect_timeout_seconds,
        socket_timeout_seconds=cfg.redis_socket_timeout_seconds,
        circuit_reset_seconds=cfg.redis_circuit_reset_seconds,
    )
    ai_client = AIEngineClient(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("Starting AgentForge Control Plane API", extra={"fields": {"env": cfg.app_env}})
        app.state.settings = cfg
        app.state.db = db_manager
        app.state.redis = redis_client
        app.state.ai_client = ai_client
        await ai_client.start()
        try:
            yield
        finally:
            await ai_client.close()
            await db_manager.dispose()
            redis_client.close()
            logger.info("Stopped AgentForge Control Plane API")

    app = FastAPI(
        title="AgentForge Control Plane API",
        version="0.2.0",
        description="Application management, auth/RBAC, agents, workflows, executions, models, approvals.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Correlation-ID", "Last-Event-ID"],
        expose_headers=["X-Correlation-ID"],
    )

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        cid = request.headers.get("X-Correlation-ID") or f"req_{uuid.uuid4().hex[:16]}"
        set_correlation_id(cid)
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = cid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/v1/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        detail = exc.detail
        error_code = f"HTTP_{exc.status_code}"
        extra = None
        if isinstance(detail, dict):
            error_code = str(detail.get("error_code") or error_code)
            detail_msg = str(detail.get("message") or detail)
            extra = {k: v for k, v in detail.items() if k not in {"error_code", "message"}}
        else:
            detail_msg = str(detail)
        return JSONResponse(
            status_code=exc.status_code,
            media_type="application/problem+json",
            content=problem_response(
                status=exc.status_code,
                title=error_code.replace("_", " ").title(),
                detail=detail_msg,
                error_code=error_code,
                extra=extra,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            media_type="application/problem+json",
            content=problem_response(
                status=422,
                title="Request validation error",
                detail="One or more request fields failed validation.",
                error_code="VALIDATION_ERROR",
                extra={"errors": exc.errors()},
            ),
        )

    @app.exception_handler(IntegrityError)
    async def integrity_exception_handler(request: Request, exc: IntegrityError):
        return JSONResponse(
            status_code=409,
            media_type="application/problem+json",
            content=problem_response(
                status=409,
                title="Database constraint conflict",
                detail="The requested operation violated a uniqueness or relational constraint.",
                error_code="CONFLICT",
            ),
        )

    @app.exception_handler(ConflictError)
    async def conflict_exception_handler(request: Request, exc: ConflictError):
        return JSONResponse(
            status_code=409,
            media_type="application/problem+json",
            content=problem_response(status=409, title="Conflict", detail=str(exc), error_code="CONFLICT"),
        )

    @app.exception_handler(NotFoundError)
    async def not_found_exception_handler(request: Request, exc: NotFoundError):
        return JSONResponse(
            status_code=404,
            media_type="application/problem+json",
            content=problem_response(status=404, title="Not found", detail=str(exc), error_code="NOT_FOUND"),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled exception in Control Plane API: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            media_type="application/problem+json",
            content=problem_response(
                status=500,
                title="Internal server error",
                detail="An unexpected error occurred.",
                error_code="INTERNAL_ERROR",
            ),
        )

    # Register domain API routers
    app.include_router(auth.router)
    app.include_router(agents.router)
    app.include_router(workflows.router)
    app.include_router(executions.router)
    app.include_router(models_mgmt.router)
    app.include_router(approvals.router)
    app.include_router(platform_proxy.router)

    @app.get("/healthz", tags=["ops"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "agentforge-api", "version": "0.2.0"}

    @app.get("/readyz", tags=["ops"])
    async def readyz():
        db_status = await app.state.db.ping_status()
        redis_status = app.state.redis.ping_status()
        ai_status = await app.state.ai_client.check_health()

        checks = {
            "postgres": db_status,
            "redis": redis_status,
            "ai_engine": ai_status,
        }
        db_ok = db_status["status"] in {"ok", "unconfigured"}
        redis_ok = redis_status["status"] in {"ok", "disabled"}
        ai_ok = ai_status["status"] == "ok"
        all_ready = db_ok and redis_ok and ai_ok

        return JSONResponse(
            status_code=200 if all_ready else 503,
            content={
                "status": "ready" if all_ready else "degraded",
                "service": "agentforge-api",
                "checks": checks,
            },
        )

    @app.get("/v1/capabilities", tags=["discovery"])
    async def capabilities() -> dict:
        ai_caps = await app.state.ai_client.fetch_capabilities()
        return {
            "service": "agentforge-api",
            "version": "0.2.0",
            "env": cfg.app_env,
            "features": {
                "safety_fail_closed": cfg.safety_fail_closed,
                "grounding_verification": cfg.grounding_verification_enabled,
                "evidence_quality": cfg.evidence_quality_enabled,
                "web_hitl": cfg.web_hitl_enabled,
                "agent_memory": cfg.agent_memory_enabled,
            },
            "uploads": {
                "max_bytes": cfg.max_upload_bytes,
                "embedding_backend": cfg.rag_embedding_backend,
            },
            "ai_engine": ai_caps or {"status": "unavailable"},
        }

    return app


app = create_app()
