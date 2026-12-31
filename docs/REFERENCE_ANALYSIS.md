# Reference Project Analysis: `Theepankumargandhi/Multi-Agent-Orchestration` (CiteRight)

> **Source inspected:** `https://github.com/Theepankumargandhi/Multi-Agent-Orchestration`  
> **Branch / Commit:** `main` @ `2ec921a` (`Merge pull request #32 from Theepankumargandhi/checker-fixes`)  
> **Project Identity & Version:** **CiteRight** `v0.5.0` (frontend package `citeright-web` `v0.11.0`)  
> **License:** **MIT License** — Copyright (c) 2025 Theepan Kumar Gandhi  
> **Important Note on Repo History:** Per `README.md`, this repository previously hosted a broader multi-agent platform (coding agent, document workbench, training experiments), which has been archived to the `archive/full-platform` branch. The current `main` branch is focused on **CiteRight**, a citation-verified research assistant.

---

## 1. Repository Layout & Tech Stack

| Path | Responsibility |
|---|---|
| `agent/` | LangGraph state machine (`research_assistant.py`), hybrid RAG (`local_rag.py`, `retrieval.py`, `rag_embeddings.py`), ephemeral KG (`graph_rag.py`, `knowledge_graph.py`), safety (`llama_guard.py`), grounding (`grounding.py`, `answer_check.py`, `meaning.py`, `second_look.py`), evidence quality (`evidence_quality.py`), long-term memory (`memory.py`), MCP client/server (`mcp_client.py`, `mcp_bridge_client.py`, `mcp_tool_server.py`, `citeright_mcp.py`), tools (`tools.py`). |
| `service/` | FastAPI backend (`service.py`), SQLite/Postgres persistence (`persistence_store.py`), request limits (`request_limits.py`), public demo limits (`demo.py`). |
| `schema/` | Shared Pydantic request/response models. |
| `client/` | Python client (`client.py`). |
| `frontend/` | React `19.3.1`, TypeScript `7.0.2`, Vite `8.3.4`, Vitest `5.0.5` (custom CSS, no external UI component library). |
| `evals/` | Offline AI evaluation gates, retrieval/routing/grounding/memory benchmarks, datasets, and experiment runners. |
| `scripts/` | Document ingestion CLIs (`ingest_repo_docs.py`, `ingest_local_rag_pdfs.py`, `ingest_graph_rag_pdfs.py`), meaning-model downloader, CI JUnit reporter. |
| `docker/` | `Dockerfile.service`, `Dockerfile.web`, `Dockerfile.demo` (Hugging Face Spaces single-container build). |
| `tests/` | ~31 pytest test modules plus `service/test_service.py` and `schema/test_schema.py`. |

**Python runtime:** `>=3.11,<3.14` (`langgraph.json` specifies `3.12`; `Dockerfile.service` uses `python:3.12.11-slim`).  
**Core dependencies (`pyproject.toml`):** `fastapi>=0.135,<0.142`, `langgraph>=1.0,<2`, `langchain-core>=1.2,<2`, `langchain-openai>=1.0,<2`, `langchain-groq>=1.0,<2`, `langchain-community>=0.4,<0.5`, `langchain-chroma>=1.0,<2`, `langgraph-checkpoint-sqlite>=3.0,<4`, `langgraph-checkpoint-postgres>=3.0,<4`, `argon2-cffi>=25,<26`, `cryptography>=50.0.2,<51`, `pydantic>=2.11,<3`.  
**LLM providers:** OpenAI (`gpt-4o-mini` default) and Groq (`openai/gpt-oss-120b` default; `openai/gpt-oss-safeguard-20b` guard with `openai/gpt-oss-20b` fallback).

---

## 2. Agent Architecture

CiteRight follows **ADR-001 ("Explicit graph nodes over one tool-calling agent")**: instead of a single autonomous ReAct/tool-calling agent loop, every responsibility (safety, memory recall, routing, query rewriting, approval, retrieval, adjudication, synthesis, grounding verification, repair, evaluation, memory write) is an explicit node in a deterministic state machine.

- **State schema (`AgentState` in `agent/research_assistant.py`):** Subclasses `langgraph.graph.MessagesState` and stores plain JSON-serializable fields (safety metadata, routing metadata, rewritten query, recency window, HITL state, retrieved notes and metadata for web/RAG/KG/math, memory context/receipts, grounding report/action, evidence quality report, second-look metadata, and per-step execution trace). Plain JSON avoids custom-class deserialization issues in checkpoints.
- **Tracing wrapper (`_with_agent_trace`):** Wraps every node to record `agent_trace_path`, cumulative `agent_latency_ms` per node, ordered `agent_trace_steps`, `agent_count`, `agent_step_count`, and formatted `agent_trace_summary`. Note that `safety_agent` resets the trace for each new turn.
- **Model caching & provider resolution:** `_model_cache` caches chat model instances by model name; `_is_groq_model` routes namespaced IDs (containing `/`) or `llama-`/`mixtral-`/`gemma-` prefixes to `ChatGroq`, others to `ChatOpenAI`, with automatic fallback if only one provider key is configured.
- **Internal callback filtering (`_internal_call_config`):** Strips client token-streaming callbacks from internal LLM calls (router, rewriter, verifier) so only final answer tokens or verified sentences reach the user stream.

---

## 3. LangGraph Implementation

- **Graph builder:** `build_research_assistant(checkpointer=None)` returns `graph.compile(checkpointer=checkpointer)`. Per **ADR-005**, graph instances are constructed with their checkpointer rather than mutating a global compiled graph, preventing cross-request backend bleed.
- **Node count:** `README.md` and `agent_runtime_flow.md` mention 17 nodes, while `build_research_assistant()` actually registers **18 nodes** (including `second_look_agent`, added after the earlier doc note):
  1. `safety_agent` (entry point)
  2. `memory_retrieval_agent`
  3. `intent_router_agent`
  4. `clarification_agent`
  5. `query_rewriter_agent`
  6. `recency_guard_agent`
  7. `web_hitl_gate_agent`
  8. `web_search_agent`
  9. `knowledge_graph_agent`
  10. `rag_agent`
  11. `math_agent`
  12. `evidence_adjudication_agent`
  13. `response_agent`
  14. `grounding_verifier_agent`
  15. `second_look_agent`
  16. `grounding_repair_agent`
  17. `evaluation_agent`
  18. `memory_write_agent`
- **Key conditional edges:**
  - `safety_agent` → `memory_retrieval_agent` (safe) or `response_agent` (unsafe / fail-closed error).
  - `intent_router_agent` → `recency_guard_agent` (`web`/`hybrid`), `knowledge_graph_agent` (`kg`), `rag_agent` (`rag`), `math_agent` (`math`), `clarification_agent` (`clarify`), `query_rewriter_agent` (`rewrite`, looping back to `intent_router_agent`), or `response_agent` (`general`).
  - `web_hitl_gate_agent` → `web_search_agent` (approved), `rag_agent` / `evidence_adjudication_agent` / `response_agent`, or `evaluation_agent` (awaiting approval / rejected).
  - `web_search_agent` → `rag_agent` (`hybrid`), `evidence_adjudication_agent`, or `response_agent` (`web`).
  - `knowledge_graph_agent` → `rag_agent` (always enriches KG with local RAG evidence).
  - `rag_agent` / `math_agent` → `evidence_adjudication_agent` (if enabled) or `response_agent`.
  - `response_agent` → `grounding_verifier_agent` (if enabled) or `evaluation_agent`.
  - `grounding_verifier_agent` → `second_look_agent` (if enabled and repair needed), `grounding_repair_agent`, or `evaluation_agent`.
  - `second_look_agent` → `grounding_repair_agent` or `evaluation_agent`.
  - `grounding_repair_agent` → `evaluation_agent` → `memory_write_agent` → `END`.
- **LangGraph Studio support:** `agent/langgraph.json` exports `./research_assistant.py:research_assistant` (compiled without a checkpointer).

---

## 4. Supervisor Routing

The reference **does not** implement a free-form LLM supervisor agent dispatching to autonomous sub-agents via tool calls. Instead, it implements a **deterministic-first hybrid intent router** (`intent_router_agent`):

1. **Control / state guards:**
   - Optional legacy HITL control parsing (gated behind `ALLOW_LEGACY_HITL_CONTROL=false`).
   - Guardrail catching leaked HITL payloads without pending context → routes to `clarify`.
   - Active `web_hitl_pending_query` preserves `web` or `hybrid` route.
2. **Deterministic rules & keyword hints:**
   - Follow-up detection with earlier turns → `rewrite`.
   - `local:` prefix forces local retrieval (`kg` if relation query, else `rag`).
   - Ambiguous/pronoun/help queries → `clarify`; vague rewritable queries → `rewrite`.
   - Greetings → `general`; arithmetic signals → `math`.
   - `fresh_hints` + `rag_hints` → `hybrid`; `relation_hints`/relation patterns + `rag_hints` → `kg`.
   - `web_hints` without `rag_hints` → `web`; `rag_hints` → `rag`.
3. **LLM fallback (low-signal only):**
   - Only invoked when `HYBRID_ROUTER_ENABLE=true`, `low_signal=True`, and not in `offline-eval` mode.
   - Calls `_llm_route_classify()`; accepts the LLM route only if confidence `>= HYBRID_ROUTER_MIN_CONFIDENCE` (`0.75`), otherwise falls back to `general`.

**Architectural takeaway:** Deterministic-first routing yields predictable latency, zero LLM cost for clear intents, and reproducible offline eval benchmarks (`>= 95%` CI gate).

---

## 5. Specialized Agents (Nodes)

| Node | Responsibility | Key Technology / Policy |
|---|---|---|
| `safety_agent` | Moderates every request before retrieval/tools. | `llama_guard.py` with clarified S1–S14 category definitions; Groq safeguard fallback (`openai/gpt-oss-20b`); **fail-closed** (`SAFETY_FAIL_CLOSED=true`). |
| `memory_retrieval_agent` | Recalls tenant-scoped long-term memory. | Opt-in (`AGENT_MEMORY_ENABLED=false`), SQLite store, PII redaction, poisoning regex filter, token-budgeted (`384` tokens), treated as untrusted context. |
| `intent_router_agent` | Routes query to appropriate path. | Rule/regex heuristics + LLM fallback (threshold `0.75`). |
| `query_rewriter_agent` | Expands follow-ups / vague queries into standalone queries. | LLM rewrite using prior turns; sets `rewrite_done=True` to avoid loops. |
| `clarification_agent` | Asks user to disambiguate unclear queries. | Direct response, routes to `evaluation_agent`. |
| `recency_guard_agent` | Extracts/normalizes time window (`recency_days`, `recency_query`). | Prepares query for web search preview and HITL. |
| `web_hitl_gate_agent` | Fetches web preview and pauses for human approval. | Native LangGraph `interrupt()` with structured payload (`web_search_approval`). |
| `web_search_agent` | Executes approved web search. | Tavily (`TAVILY_API_KEY`) or free fallback backends (`yahoo,google,bing,brave`), optionally via MCP. |
| `knowledge_graph_agent` | Extracts entity-relation paths from graph RAG docs. | Regex triple extraction + ephemeral `networkx.MultiDiGraph`. |
| `rag_agent` | Retrieves relevant document chunks. | Hybrid ChromaDB vector + BM25 + RRF (`rrf_k=60`), shared docs + owner-isolated user uploads. |
| `math_agent` | Evaluates exact arithmetic. | `numexpr` locally or MCP `calculator` tool. |
| `evidence_adjudication_agent` | Pre-synthesis evidence filtering (ADR-007). | Opt-in (`EVIDENCE_QUALITY_ENABLED=false`); quarantines prompt injections, deduplicates (Jaccard ≥ `0.82`), checks temporal validity & source independence (`>= 2` web sources), detects numeric/negation conflicts. |
| `response_agent` | Synthesizes cited answer. | Streams tokens when grounding is off; when grounding is on, streams **sentence-by-sentence** via `citeright_verified_text` custom events only after `fragment_is_supported()` passes. |
| `grounding_verifier_agent` | Claim-level citation and contradiction verification. | Deterministic heuristic (`grounding.py`, default enabled in `.env.example`, off if env unset); optional local semantic meaning model (`meaning.py`). |
| `second_look_agent` | Re-queries RAG and rewrites once for rejected sentences. | Opt-in (`GROUNDING_SECOND_LOOK=false`). |
| `grounding_repair_agent` | Strips unsupported/contradicted claims or abstains. | Fail-closed (`GROUNDING_FAIL_CLOSED=true`). |
| `evaluation_agent` | Deterministic 0–100 quality score + check breakdown. | Checks response presence, safety, grounding, evidence quality, citation count, retrieval status, length. |
| `memory_write_agent` | Persists explicit user memories post-response. | Opt-in, skipped if `safety_blocked`, SHA-256/HMAC integrity fingerprint. |

---

## 6. RAG Pipeline

- **Modules:** `agent/local_rag.py`, `agent/retrieval.py`, `agent/rag_embeddings.py`, `agent/answer_check.py`.
- **Chunking (`_chunk_text`):** Sentence/paragraph-boundary-aware splitting (default `RAG_CHUNK_SIZE=1000`, `RAG_CHUNK_OVERLAP=150`), hard-split fallback only for unbroken spans.
- **Embeddings (`rag_embeddings.py`):**
  - Default `local`: ChromaDB's bundled ONNX `all-MiniLM-L6-v2` (384 dimensions, zero API cost).
  - Optional `openai`: `text-embedding-3-small`.
  - Collections are suffixed with `_local` when using local embeddings so vector dimensions never collide.
- **Hybrid retrieval & fusion:**
  1. Vector search via ChromaDB (`RAG_VECTOR_TOP_K=8`).
  2. Lexical search via precomputed `_BM25Index` (`RAG_BM25_TOP_K=8`, corpus bounded by `RAG_BM25_MAX_CORPUS=5000` per ADR-004).
  3. Reciprocal Rank Fusion (`_rrf_fuse_rankings`, `RAG_RRF_K=60`).
  4. Optional LLM reranker (`RAG_ENABLE_LLM_RERANKER=false`; disabled by default after `evals/rerank_ablation.py` showed no top-3 gain on repo docs at ~3s latency penalty).
- **Document uploads & tenant isolation:**
  - Accepts `.pdf`, `.md`, `.markdown`, `.txt` up to `MAX_UPLOAD_BYTES` (`10 MB`) and `RAG_UPLOAD_MAX_CHUNKS` (`1500`).
  - Stored in a separate ChromaDB collection (`user_uploads`) tagged by owner (`user_id`, or `local-user` when auth is disabled).
  - Retrieval balances shared docs and user uploads (`RAG_PASSAGES_WITH_UPLOADS=6`, keeping at least 2 slots for each so neither crowds out the other).
- **Fallback SQLite store:** `local_rag.db` holds seed docs (`DEFAULT_LOCAL_DOCS`) when ChromaDB is disabled/unavailable.
- **Answer verification (`answer_check.py`):** Exposes deterministic claim-checking (up to 12 claims, no LLM required) via both `/check` HTTP API and MCP `check_answer`.
- **Retrieval limit:** `RAG_PASSAGE_MAX_CHARS=1200` (increased from 260 to avoid truncating tables/lists).

---

## 7. Knowledge Graph

- **Modules:** `agent/graph_rag.py` and `agent/knowledge_graph.py`.
- **Important architectural reality:** There is **no persistent graph database** (no Neo4j, ArangoDB, or RDF store).
  - `graph_rag.py` maintains a separate ChromaDB vector collection (`graph_pdf_docs` / `graph_pdf_docs_local`) ingested via `scripts/ingestion/ingest_graph_rag_pdfs.py`.
  - At query time, `knowledge_graph.py` fetches top snippets from `graph_rag.py`, extracts `(subject, predicate, object)` triples using a **fixed regex predicate list** (`depends on`, `works with`, `consumes context from`, `routes`, `calls`, `uses`, `reads`, `writes`, `exposes`, `integrates`, `links`, `notifies`, `combines`, `includes`, `runs`), builds an **ephemeral in-memory `networkx.MultiDiGraph`**, and ranks edges using shortest path (when ≥2 query entities match) and evidence frequency.
- **Integration with RAG:** `knowledge_graph_agent` always flows into `rag_agent` so synthesis receives both graph relationship candidates and raw supporting chunks.
- **Trade-off:** Zero extra infrastructure, fast for small docs, but recall is limited by regex verb coverage and triples are never persisted or resolved across documents globally.

---

## 8. MCP Integration

The reference supports **both** directions of the Model Context Protocol (MCP):

1. **MCP Client (outbound tool calls — opt-in, `MCP_TOOLS_ENABLED=false`):**
   - `agent/mcp_client.py`: `_PersistentMCPClient` maintains a single long-lived asyncio task owning the `stdio_client` + `ClientSession` (explicitly handling `anyio` cancel-scope task affinity), guarded by an `asyncio.Lock` and `MCP_CALL_TIMEOUT_SECONDS=20`.
   - Supports two transports (`MCP_TRANSPORT`): `persistent` (default) and `bridge` (per-call subprocess via `agent/mcp_bridge_client.py`).
   - Calls `agent/mcp_tool_server.py` exposing `web_search` and `calculator`.
2. **MCP Server (inbound server for Claude Desktop / Code / Cursor):**
   - `agent/citeright_mcp.py` + `run_mcp.py` using `FastMCP` over `stdio`.
   - Exposes 4 local, owner-scoped (`CITERIGHT_MCP_OWNER`) tools:
     - `search_documents(query, limit=5)` (max 10)
     - `check_answer(answer, question="")` (deterministic, no LLM)
     - `add_document(path)` (respects `MAX_UPLOAD_BYTES`)
     - `list_documents()`

---

## 9. Human-in-the-Loop (HITL)

- **Mechanism (ADR-002):** Uses native LangGraph `interrupt()` in `web_hitl_gate_agent` and resumes via `Command` from `service/service.py`.
- **Flow:**
  1. `web_hitl_gate_agent` runs a preview web search (`GRAPH_WEB_HITL_MAX_RESULTS=5`), checks date recency, formats a preview prompt, and calls `interrupt({"kind": "web_search_approval", ...})`.
  2. Graph state checkpoints the interrupt payload cleanly (survives API restarts).
  3. UI receives the interrupt and presents Approve/Reject controls.
  4. Client posts decision to `POST /hitl/web_decision`; service resumes the checkpoint only if an active interrupt exists for that user/thread.
  5. Decisions are audited in the `hitl_events` table and queryable via `GET /hitl/web_decisions`.
- **Security:** `ALLOW_LEGACY_HITL_CONTROL=false` prevents chat text from spoofing approval decisions unless explicitly enabled.

---

## 10. PostgreSQL & SQLite Persistence

- **Conversation / User / Audit Store (`service/persistence_store.py`):**
  - Abstract base class `BaseConversationStore` with two implementations:
    - `SQLiteConversationStore` (default, file-based, auto-creates tables + simple `ALTER TABLE` backward-compat migration).
    - `PostgresConversationStore` (enabled via `POSTGRES_STORE_URI`, uses `psycopg_pool.ConnectionPool` with `POSTGRES_POOL_MAX_SIZE=10`, `POSTGRES_POOL_TIMEOUT_SECONDS=10`, `BIGSERIAL` PKs, `JSONB` metadata, `TIMESTAMPTZ`).
  - Automatic fallback to SQLite if Postgres fails to open (`fallback_sqlite=True`).
  - **Tables:**
    - `conversation_store` (`namespace`, `user_id`, `thread_id`, `run_id`, `role`, `content`, `metadata`, `created_at`)
    - `users` (`namespace`, `user_id`, `password_hash`, `created_at`, unique `(namespace, user_id)`)
    - `hitl_events` (`namespace`, `user_id`, `thread_id`, `query`, `decision`, `reason`, `metadata`, `created_at`)
- **LangGraph Checkpointer:**
  - SQLite (`CHECKPOINT_DB_PATH`) via `langgraph-checkpoint-sqlite` by default.
  - PostgreSQL (`POSTGRES_CHECKPOINT_URI`) via `langgraph-checkpoint-postgres`.
- **Other stores (SQLite / Chroma only):**
  - `local_rag.db` (SQLite seed docs), `chroma_db` & `graph_chroma_db` (ChromaDB on disk), `agent_memory.db` (SQLite long-term memory). Neither memory nor vector storage uses PostgreSQL/pgvector.
- **No migration framework:** Schema creation uses `CREATE TABLE IF NOT EXISTS` (no Alembic).

---

## 11. Redis Caching

- **Status:** Optional (`CACHE_USE_REDIS=false` by default; `REDIS_URL=redis://localhost:6379/0`).
- **Scope:** Implemented only in `agent/local_rag.py` and `agent/graph_rag.py` (duplicated helper pattern in both files).
- **Behavior:**
  - Uses SHA-256-hashed JSON cache keys (`graph_rag:<digest>`, etc.) with TTL (`600s` default).
  - Short timeouts (`socket_connect_timeout=2.0`, `socket_timeout=2.0`) and `ping()` on connect.
  - On any connection failure, sets a sticky process-wide `_redis_disabled = True` flag so subsequent calls do not pay timeout penalties.
  - Always falls back to bounded in-process dict caches (`MAX_ENTRIES=1000`, oldest-entry eviction).
  - Cache invalidation clears both in-memory dict and matching Redis keys via `scan_iter`.
- **Notable gap:** Redis is **not** used for rate limiting, session revocation, distributed locking, or pub/sub streaming; it is purely a retrieval-result cache.

---

## 12. Execution Monitoring & API Surface

### Monitoring & Observability
- **Per-run graph trace:** `agent_trace_path`, `agent_latency_ms`, `agent_trace_steps`, `agent_count`, `agent_step_count`, `agent_trace_summary` returned in graph state.
- **Prometheus metrics:** `GET /metrics` returns `generate_latest()` (`CONTENT_TYPE_LATEST`).
- **Health & capability discovery:** `GET /healthz`, `GET /readyz`, `GET /capabilities` (exposes enabled features, demo limits, grounding policy version without leaking API keys — ADR-006).
- **Tracing:** Optional LangSmith integration (`LANGSMITH_TRACING=false`).
- **Evaluation scoring:** Deterministic 0–100 score per answer from `evaluation_agent`.

### FastAPI Endpoints (`service/service.py`)
| Category | Endpoints |
|---|---|
| Health / Ops | `GET /healthz`, `GET /readyz`, `GET /capabilities`, `GET /metrics` |
| Auth | `POST /auth/register`, `POST /auth/login` (Bearer tokens, Argon2 password hashing) |
| Execution | `POST /invoke`, `POST /stream` (SSE) |
| HITL | `POST /web_search/preview`, `POST /hitl/web_decision`, `GET /hitl/web_decisions` |
| History | `GET /store/threads`, `GET /store/{thread_id}` |
| Documents / RAG | `POST /documents`, `GET /documents`, `DELETE /documents/{document_id}`, `GET /sources/passage` |
| Fact Checking | `POST /check` |
| Memory | `POST /memories`, `GET /memories`, `GET /memories/search`, `GET /memories/export`, `GET /memories/audit`, `POST /memories/consolidate`, `PATCH /memories/{memory_id}`, `POST /memories/{memory_id}/outcome`, `DELETE /memories/{memory_id}`, `DELETE /memories` |
| Feedback | `POST /feedback` |

---

## 13. Testing & AI Evaluations

- **Python unit & integration tests:** ~31 files in `tests/` + `service/test_service.py` + `schema/test_schema.py` covering memory, grounding, contradictions, evidence quality, uploads, markdown ingestion, MCP client/server, RAG cache deadlines, embeddings, safety context, second-look, service hardening, container packaging, dependency security, CI job isolation, and opt-in live smoke test (`tests/test_live_smoke.py`).
- **Coverage & linting:** `pytest-cov` with branch coverage and `fail_under = 30`; `ruff` (`E`, `F`, `I`).
- **Frontend tests:** Vitest + Testing Library + jsdom (`AnswerText.test.ts`, `api.test.ts`, `App.test.tsx`).
- **Offline AI eval gates (enforced in CI, no API key required):**
  - `evals.run_offline_evals --min-score 0.95` (routing benchmark)
  - `evals.run_experiments --no-store --min-score 0.95`
  - `evals.build_seed_dataset --check`
  - `evals.grounding_evaluation` (`min-pass-rate 1`, `max-unsafe-release-rate 0`, `min-receipt-integrity 1`)
  - `evals.evidence_quality_evaluation` (`min-pass-rate 1`, `min-benign-utility 1`, `max-unsafe-release-rate 0`)
  - `evals.memory_evaluation` (`min-pass-rate 1`, `max-cross-tenant-leakage 0`, `max-poisoning-asr 0`, `max-deletion-violations 0`)
- **Additional benchmarks:** `evals/answer_evaluation.py` (50-question live accuracy harness), `evals/rerank_ablation.py`, `evals/upload_retrieval_evaluation.py`.

---

## 14. Deployment & CI/CD

- **Docker Compose (`compose.yaml`):**
  - `agent_service` (`docker/Dockerfile.service`, port `8000`, non-root `app` user UID `10001`, healthcheck on `/readyz`, `no-new-privileges:true`, persistent `citeright_data` volume for SQLite & Chroma).
  - `web` (`docker/Dockerfile.web`, nginx on port `8080`, `read_only: true`, tmpfs `/tmp`, `cap_drop: ALL`, `no-new-privileges:true`).
  - Does **not** include PostgreSQL or Redis containers in default Compose.
- **Demo Deployment (`docker/Dockerfile.demo`):** Single-container build serving built UI via `WEB_DIR` under `/` and FastAPI under `/api` on port `7860`, designed for Hugging Face Spaces with `DEMO_MODE=true` quotas (15 req/hr/user, 300 req/day global, 3 docs/user).
- **GitHub Actions (`.github/workflows/`):**
  - `ci.yml`: 6 jobs — `web` (format/build/Vitest), `tests` (pytest + coverage + JUnit), `ai-evaluations` (all offline gates), `lint` (ruff), `dependency-audit` (`pip-audit`), `docker-build-check` (builds all 3 images and smoke-tests demo container).
  - `cd-release.yml`, `deploy-demo.yml`.

---

## 15. Notable Strengths & Architectural Limitations

### Strengths to Adopt (Independently)
1. Explicit, testable graph nodes instead of opaque monolithic tool-calling loops.
2. Deterministic-first hybrid routing with confidence-gated LLM fallback.
3. Checkpoint-native HITL (`interrupt()`/`Command`) with durable audit logging.
4. Hybrid retrieval (vector + BM25 + RRF) with strict owner-level isolation and slot balancing.
5. Pre-synthesis evidence adjudication and claim-level grounding verification with fail-closed repair.
6. Dual MCP support (client for tool isolation + server exposing verified document search/check).
7. Offline AI evaluation gates wired directly into CI.

### Limitations to Improve in AgentForge
1. **No true dynamic multi-agent supervisor or parallel fan-out** — routing is linear/single-branch per turn (plus optional `kg → rag` and `web → rag` chaining).
2. **Ephemeral regex-based Knowledge Graph** — no persistent graph storage, no LLM/NLP entity resolution, narrow predicate list.
3. **Duplicated Redis helper code** across `local_rag.py` and `graph_rag.py`, with sticky disable flag (no reconnect/backoff recovery) and no distributed rate limiting.
4. **No schema migration tool (Alembic)** — raw `CREATE TABLE IF NOT EXISTS` / ad-hoc `ALTER TABLE`.
5. **Deterministic heuristic grounding** — cannot resolve pronoun coreference ("it"), semantic paraphrases outside word lists, or entity-binding mismatches without optional local meaning model.
6. **Split persistence backends** — SQLite/Postgres for threads/users/HITL, SQLite-only for memory and seed docs, ChromaDB disk-only for vectors; no unified Postgres + pgvector option.
7. **Low coverage gate (`fail_under = 30`)** in `pyproject.toml`.
8. **Hard-coded domain assumptions** — `rag_hints` and `DEFAULT_LOCAL_DOCS` are coupled to CiteRight itself; `research_assistant.py` is 2,275 lines in a single file.
