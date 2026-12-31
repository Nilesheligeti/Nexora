# AgentForge Engineering Test Report

**Date:** 2026-12-31  
**Environment:** Windows, Python 3.14.2 (`.venv`), local Ollama reachable at `http://127.0.0.1:11434` (`gemma3:1b`, `llama3.2:3b`, `deepseek-r1:1.5b`, `qwen2.5:3b`, `nomic-embed-text:latest`).  
**Unavailable locally:** `node`, `npm`, `npx`, `docker`, `psql` (PostgreSQL server), `redis-cli` (Redis server), and cloud LLM API keys (`groq`, `gemini`, `deepseek`, `openai`).

---

## Executive Summary

| Suite | Command | Collected / Passed | Duration | Status |
|---|---|---:|---:|---|
| Syntax check | `python -m compileall` (via `scripts/check.ps1`) | All modules | — | PASS |
| Shared common package | `packages/common/tests` | **4 / 4** | `0.76s` | PASS |
| Control Plane API (`apps/api`) | `apps/api/tests` | **11 / 11** | `128.31s` | PASS |
| AI Execution Engine (`services/ai-engine`) | `services/ai-engine/tests` | **37 / 37** | `17.78s` | PASS |
| **Total automated Python tests** | `scripts/check.ps1` | **52 / 52** | `~2m54s` | **PASS** |
| Frontend static import verification | Python AST/regex import walk (`apps/web/src`) | **20 TS/TSX files, 0 missing relative imports** | — | PASS (static only) |
| Frontend unit/component/E2E (Vitest / Playwright / `vite build`) | Not runnable (`node`/`npm` not installed) | **Not executed** | — | BLOCKED (env) |

> **Warning recorded:** `chromadb/telemetry/opentelemetry/__init__.py:128` emits one `DeprecationWarning` (`asyncio.iscoroutinefunction` deprecated in Python 3.16). No test failures occurred.

---

## Detailed Coverage Matrix

### 1. Backend (`apps/api/tests`) — 11 Tests Passed

| Test File | Categories Covered | Key Assertions Verified |
|---|---|---|
| `test_foundation.py` | Config, health, readiness, capabilities | `/healthz`, `/readyz` honest degraded status when dependencies offline, `/v1/capabilities` |
| `test_database_persistence.py` | Database, migrations, repositories | Alembic SQLite upgrade/downgrade/re-upgrade, all 17 persistent entities + `User`/`WorkspaceMember`, foreign keys, soft delete, pagination, workspace isolation, atomic `decide_once` |
| `test_api_endpoints.py` | Auth, API, RBAC, workflows, executions, approvals, models | Registration/login/Argon2id/JWT, RBAC (`viewer < builder < admin < owner`), agent CRUD + versioning + rollback + duplication, DAG cycle validation, atomic graph save, honest `503` on unreachable AI engine, approval approve/reject/409 conflict, AES-256-GCM encrypted key storage, 5-provider catalog + DeepSeek + honest `MISSING_CREDENTIALS` |
| `test_e2e_integration.py` | Full live 2-service E2E (17 lifecycle steps) | Spawns real `uvicorn` instances for both `apps/api` and `services/ai-engine`; tests Auth → LLM config → Agent creation → Workflow DAG → Math+Eval+WebSocket → Real document upload + ChromaDB RAG + KG + citations → HITL pause (`WAITING_HITL`) + WebSocket pause event + Approve resume same checkpoint + Reject cleanup → Safety fail-closed block → Monitoring counts → Live Ollama `gemma3:1b` generation |
| `test_security_audit.py` | Security regression suite (NEW) | Defensive headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control: no-store`), admin→owner privilege escalation block (`403`), cross-workspace `llm_configuration_id` IDOR block (`404`), SSRF blocks (`169.254.169.254`, `file://`, loopback cloud URL), upload validation (`.exe` `400`, empty `400`, oversized `413`), tool approval bypass block (`PENDING` `409`, expired `410`, missing `404`) |

### 2. AI Engine (`services/ai-engine/tests`) — 37 Tests Passed

| Test File | Categories Covered | Key Assertions Verified |
|---|---|---|
| `test_foundation.py` | Runtime foundation & internal auth | `/healthz`, signed internal JWT enforcement, `/internal/v1/capabilities` |
| `test_execution_engine.py` | Supervisor routing, multi-agent, checkpoints | Dynamic `StateGraph` routing, parallel `Send()`, conditional branches, retries, timeout fallback, SQLite checkpoint persistence |
| `test_llm_gateway.py` | Multi-provider LLM gateway | Ollama/Groq/Gemini/DeepSeek/OpenAI adapters, `429` retry-after backoff, Gemini `x-goog-api-key`, credential validation, streaming |
| `test_specialized_agents.py` | All 12 specialized agents | `safety_agent`, `intent_agent`, `clarification_agent`, `query_rewriter_agent`, `recency_guard_agent`, `human_approval_agent`, `web_research_agent`, `knowledge_graph_agent`, `rag_agent`, `math_agent`, `response_generation_agent`, `evaluation_agent` |
| `test_advanced_orchestration.py` | Orchestration patterns | Sequential, parallel, conditional, supervisor, hierarchical (`hierarchical_lead`), dynamic delegation, cancellation, SSE event replay, workflow validator |
| `test_document_intelligence.py` | RAG & Knowledge Graph | Real PDF (`pypdf`), DOCX (`python-docx`), MD, TXT extraction; chunking; live `chromadb.PersistentClient`; BM25 + RRF + reranking; prompt-injection quarantine; workspace/user isolation; deletion; NetworkX multi-hop shortest path |
| `test_mcp_and_hitl.py` | MCP & Human-in-the-Loop | Built-in tools (`calculator`, `web_search`, `document_search`, sandboxed `file_ops`), path traversal block, MCP Streamable HTTP JSON-RPC discovery/execution, permission denial, TTL approval expiry, native LangGraph `interrupt()` + `Command(resume=...)` |
| `test_security_and_concurrency.py` | Security & concurrency (NEW) | SSRF `validate_outbound_url` unit checks, MCP metadata SSRF rejection, spoofed PDF/DOCX magic-byte rejection, filename traversal sanitization, tool `TOOL_TIMEOUT` & `PERMISSION_DENIED`, 10 concurrent `ExecutionEngine.invoke()` runs with zero cross-run state bleed |

### 3. Shared Package (`packages/common/tests`) — 4 Tests Passed
- Structured logging correlation IDs, internal JWT mint/verify/expiry/tamper rejection, RFC 9457 error formatting, resilient Redis client fallback behavior.

### 4. Frontend (`apps/web`) — Static Verification Only
- **Status:** `node`, `npm`, and `npx` are **not installed** in this local environment.
- **Verified statically:** All **20** `.ts`/`.tsx` files under `apps/web/src` (including all 14 pages, React Flow `WorkflowBuilderPage`, `AIChatPage` with WebSocket+SSE, `ExecutionCenterPage`, `ModelSelector`, and `api.ts`) resolve with **0 missing relative imports**, and static scan found zero `dangerouslySetInnerHTML`, `innerHTML`, `eval()`, `new Function()`, or embedded API keys.
- **Not verified:** TypeScript compilation (`tsc --noEmit`), Vite bundle (`vite build`), React component tests (Vitest/RTL), Workflow Builder interactive drag/connect tests, and Playwright browser execution-status tests.

---

## Unresolved Gaps (Honest Status)
1. **Frontend runtime & component tests not executed:** Install Node.js 20+ and run `npm install && npx tsc --noEmit && npm run build`, plus add Vitest/React Testing Library tests for `WorkflowBuilderPage`, `AIChatPage`, `ExecutionCenterPage`, and `ModelSelector`.
2. **PostgreSQL 16 + pgvector & Redis 7 live tests not executed:** Local machine lacks `psql`/`redis-cli`/`docker`. Migrations were verified via offline Postgres DDL generation and live SQLite execution, not against a live PostgreSQL 16 instance.
3. **Cloud LLM live calls not executed:** No API keys configured for `groq`, `gemini`, `deepseek`, or `openai`. Adapters are verified via mocked HTTP transports and honest `MISSING_CREDENTIALS` behavior.
4. **Live WebSocket polling latency & load:** Verified end-to-end replay, pause (`WAITING_HITL`), and auth rejection; sustained multi-client WebSocket load testing has not been performed.
