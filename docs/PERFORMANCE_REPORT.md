# AgentForge Performance Report

**Date:** 2026-12-31  
**Hardware / Runtime:** Local Windows workstation, Python 3.14.2 (`.venv`), file-backed SQLite (`sqlite+aiosqlite`, Alembic head), ChromaDB local persistent store, live Ollama on `http://127.0.0.1:11434`.  
**Not measured locally:** PostgreSQL 16 connection pool under concurrent writers, Redis 7 latency, Vite production bundle size, cloud LLM TTFB.

> Every figure below is directly measured from live runs in this session. Nothing is estimated or fabricated.

---

## 1. AI Engine Execution, Concurrency, Timeout & Memory

Measured directly against `ExecutionEngine(registry=build_default_registry(llm_gateway=None), enable_hitl_interrupt=False)` with `shared_context={"skip_llm": True}`:

| Metric | Measured Value | Notes |
|---|---:|---|
| Single deterministic math workflow (`p50`, n=10) | **35.54 ms** | Full LangGraph `StateGraph` (`safety_check → classify_intent → supervisor_planner → execute_worker → synthesizer`) |
| Single deterministic math workflow (`p95`, n=10) | **36.00 ms** | Very low variance (0.46 ms spread) |
| Sequential 10 runs total wall time | **352.75 ms** | Sum of 10 sequential `ainvoke()` calls |
| Concurrent 10 runs (`asyncio.gather`) wall time | **350.59 ms** | **28.52 req/s** (**1.01×** speedup vs sequential — see bottleneck analysis below) |
| Concurrent 25 runs (`asyncio.gather`) wall time | **868.93 ms** | **28.77 req/s**; linear scaling, zero errors, zero state bleed |
| LLM soft timeout accuracy (`timeout_seconds=0.25` vs 5s hang) | **253.62 ms** | Returned `None` cleanly (**+3.62 ms** scheduling overhead) |
| Live local Ollama generation (`gemma3:1b`) | **3,221.16 ms** | Single prompt `"Reply with OK only."` via `UnifiedLLMGateway` (CPU-bound local inference) |
| Python heap delta (`tracemalloc` current) | **3,840.7 KB** (~3.75 MB) | After warm-up + 45 workflow runs |
| Python heap peak (`tracemalloc` peak) | **3,966.5 KB** (~3.87 MB) | No unbounded in-memory leak observed over 45 runs |

---

## 2. Control Plane API & Database Queries (Alembic-Migrated SQLite)

Measured via `fastapi.testclient.TestClient` against a real Alembic-migrated file-backed SQLite database (`ai_engine_url` intentionally pointed to closed local port `127.0.0.1:59994`):

| Operation | Measured Value | Notes |
|---|---:|---|
| `POST /v1/auth/register` (Argon2id hash + user/workspace/member insert) | **336.34 ms** | Argon2id CPU-hard hashing dominates (expected security cost) |
| `POST /v1/auth/login` (Argon2id verify + workspace join + JWT mint) | **150.58 ms** | Expected Argon2id verification cost |
| `POST /v1/workspaces/{ws}/agents` (n=50, `p50`) | **37.04 ms** | Inserts `Agent` + `AgentConfiguration` + `AgentVersion` + SHA-256 checksum |
| `POST /v1/workspaces/{ws}/agents` (n=50, `p95`) | **41.39 ms** | Stable under sequential writes |
| `GET /v1/workspaces/{ws}/agents?limit=50` (n=20, `p50`) | **27.64 ms** | Count subquery + paginated fetch of 50 rows |
| `GET /v1/workspaces/{ws}/agents?limit=50` (n=20, `p95`) | **35.99 ms** | — |
| `GET /v1/workspaces/{ws}/monitoring/summary` (n=10, `p50`) | **2,631.24 ms** | **Bottleneck identified** (see below) |
| `GET /v1/workspaces/{ws}/monitoring/summary` (n=10, `p95`) | **2,952.31 ms** | Dominated by synchronous probe to unreachable AI engine port on Windows |

### Full Suite Wall-Clock Timing
- `packages/common/tests` (4 tests): **0.76s**
- `services/ai-engine/tests` (37 tests, including live ChromaDB + 10 concurrent runs): **17.78s**
- `apps/api/tests` (11 tests, including full live 2-service `uvicorn` E2E + live Ollama `gemma3:1b`): **128.31s**

---

## 3. Bottlenecks & Unresolved Performance Issues

1. **`GET /monitoring/summary` stalls ~2.6s when AI Engine is unreachable (High impact on UI polling):**
   - **Root cause:** `AIEngineClient.check_health()` uses `service_request_timeout_seconds` (`10s` default) and hits TCP connect-refused latency (~2.6s on Windows loopback) synchronously on every dashboard load, with no circuit breaker or short cached health status.
   - **Recommended fix:** Add a short `probe_timeout` (`1.0–1.5s`), a 5–10s TTL health cache or circuit breaker (matching `ResilientRedisClient`), and run the 7 DB count queries in a single SQL statement / `asyncio.gather` on PostgreSQL.
2. **CPU-bound LangGraph orchestration shows 1.01× async speedup on non-I/O tasks:**
   - **Root cause:** Purely deterministic runs (`skip_llm=True`) do synchronous Python/Pydantic/regex work on the single event loop with minimal `await` I/O suspension. Concurrency yields major gains when tasks await network I/O (LLMs, web search, MCP, Postgres), not CPU-bound steps.
   - **Recommended fix:** Run multiple uvicorn workers (`--workers N`) in production and offload heavy PDF/DOCX extraction or embedding calls to a worker threadpool (`asyncio.to_thread`) or Celery/background queue.
3. **Per-request `httpx.AsyncClient` instantiation (`apps/api/app/ai_client.py`, `models_mgmt.py`, `platform_proxy.py`, `mcp/client.py`):**
   - **Impact:** Creates a fresh TCP/TLS connection pool per call under load.
   - **Recommended fix:** Share a lifespan-managed `httpx.AsyncClient` inside `AIEngineClient` and `MCPClientManager` for HTTP keep-alive connection reuse.
4. **WebSocket event tailing uses 250ms DB polling (`apps/api/app/routers/executions.py`):**
   - **Impact:** Opens up to 4 short-lived DB sessions per second per connected client while a run is active. Good for durability and avoiding held connections, but does not scale linearly to thousands of simultaneous clients.
   - **Recommended fix:** Add Redis Pub/Sub or PostgreSQL `LISTEN/NOTIFY` push fan-out in production, keeping DB polling as fallback.
5. **Local Ollama cold-start & CPU inference latency (~3.2s for short reply):**
   - Note that the previous benchmark hit `AttributeError` when reading `gen.usage.total_tokens` after generation returned in `3,221.16 ms`; token count wasn't captured for that specific run (previous verified run of `gemma3:1b` used 25 tokens in `6,307.91 ms`).

---

## 4. Database Indexing & Query Hygiene Verified
- Foreign keys enforced (`PRAGMA foreign_keys=ON` on SQLite; native FKs on Postgres).
- Composite tenant-scoped indexes exist across hot query paths (`ix_executions_ws_status_created`, `ix_exec_events_ws_exec_seq`, `ix_exec_logs_ws_exec_created`, `ix_approvals_ws_user_status`, `ix_knowledge_docs_ws_vis_status`, `ix_messages_ws_conv_created`).
- All list endpoints use bounded `LIMIT`/`OFFSET` pagination (`le=200`).
- `DatabaseManager` uses `pool_pre_ping=True` and configurable `pool_size`/`max_overflow` on PostgreSQL.
