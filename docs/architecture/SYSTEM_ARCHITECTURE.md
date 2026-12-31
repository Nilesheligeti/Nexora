# System Architecture — AgentForge Multi-Agent Orchestration Platform

> **Architecture Baseline & Assumption Notice:**  
> Inspection of `c:\Users\91888\Desktop\AgentFordge(1)` found **no existing application source code** (only [REFERENCE_ANALYSIS.md](../REFERENCE_ANALYSIS.md)). Consequently, this specification establishes a **greenfield reference baseline** aligned with the concepts independently analyzed from `Theepankumargandhi/Multi-Agent-Orchestration` (CiteRight `v0.5.0`, MIT).  
> **Spring Boot is intentionally NOT included**, as it was not present in the workspace. Instead, a single cohesive Python ecosystem (`FastAPI` Control Plane + `FastAPI/LangGraph` AI Execution Engine) minimizes operational complexity and duplicated tooling. Because the Control Plane and AI Engine communicate strictly over versioned HTTP/SSE contracts and isolated PostgreSQL schemas, an existing application backend (Spring Boot, Node.js, etc.) can replace the Control Plane later without redesigning the AI Engine.

---

## 1. High-Level Architectural Topology

```mermaid
flowchart TB
    subgraph Client["Client Layer"]
        WEB["React 19 + TypeScript + Vite SPA"]
        EXT_MCP["External MCP Clients (Claude / Cursor)"]
    end

    subgraph Edge["Edge / Gateway"]
        GW["Reverse Proxy / API Gateway (TLS, CORS, Size Limits)"]
    end

    subgraph ControlPlane["Application Management — Control Plane (apps/api)"]
        API["FastAPI App Backend"]
        AUTH["Auth & RBAC Middleware (JWT + Argon2)"]
        REG["Agent, Workflow & MCP Registry"]
        DOCS["Document Upload & Ingestion Orchestrator"]
        HIST["Run History, HITL Audit & Memory Admin"]
        SSE_PUB["SSE Stream Broker"]
    end

    subgraph AIEngine["AI Execution Engine (services/ai-engine) — Internal Only"]
        ENGINE["FastAPI Runtime Host"]
        LG["LangGraph State Machine & Supervisor"]
        DYN["Dynamic Agent Factory"]
        LLM_GW["Multi-Provider LLM Gateway"]
        SAFETY["Safety Guard (Fail-Closed)"]
        RAG["Hybrid RAG Pipeline (Vector + BM25 + RRF)"]
        KG["Knowledge Graph Service (Persistent PG + NetworkX)"]
        VERIFY["Evidence Adjudication & Grounding Verifier"]
        MCPC["MCP Client Pool (stdio / Streamable HTTP)"]
    end

    subgraph Adapters["Inbound MCP Adapter"]
        MCPS["FastMCP Server (search / check_answer)"]
    end

    subgraph Data["Persistence & Caching"]
        PG[("PostgreSQL 16 + pgvector\n(schemas: app, langgraph)")]
        REDIS[("Redis 7\n(cache, pub/sub, rate limits, locks)")]
        OBJ[("Object Storage\n(S3 / Local Dev Volume)")]
    end

    subgraph Providers["External Providers"]
        LLMS["OpenAI / Groq / Anthropic / Gemini / Ollama"]
        WEBSEARCH["Tavily / Fallback Search"]
        EXT_TOOLS["External MCP Tool Servers"]
        OTEL["OTel Collector / Prometheus / LangSmith"]
    end

    WEB -->|HTTPS REST + SSE| GW
    GW --> API
    EXT_MCP -->|stdio / HTTP| MCPS
    MCPS --> API

    API --> AUTH --> REG
    API --> DOCS
    API --> HIST
    API --> SSE_PUB

    API -->|Internal REST + HMAC JWT| ENGINE
    ENGINE --> LG
    LG --> DYN
    LG --> SAFETY
    LG --> LLM_GW
    LG --> RAG
    LG --> KG
    LG --> VERIFY
    LG --> MCPC

    API --> PG
    API --> REDIS
    DOCS --> OBJ

    LG --> PG
    RAG --> PG
    KG --> PG
    RAG --> REDIS
    KG --> REDIS
    ENGINE --> REDIS
    SSE_PUB <-->|Pub/Sub| REDIS

    LLM_GW --> LLMS
    SAFETY --> LLMS
    MCPC --> EXT_TOOLS
    MCPC --> WEBSEARCH

    API -.-> OTEL
    ENGINE -.-> OTEL
```

---

## 2. Core Architectural Principles

1. **Strict Control Plane / AI Runtime Separation:** Application management (identity, tenancy, CRUD registries, audit logs, upload lifecycle, billing/quotas) lives in `apps/api`. All LLM calls, LangGraph state transitions, RAG/KG queries, MCP invocations, and verification logic live in `services/ai-engine`.
2. **Dynamic, Registry-Driven Agents:** Agents are defined as versioned declarative specifications in PostgreSQL (`app.agent_definitions` + `app.agent_versions`) rather than hard-coded Python files, enabling runtime creation, editing, and supervisor composition.
3. **Hybrid Deterministic-First Supervisor:** Clear intents take fast deterministic routes (zero wasted LLM calls); ambiguous or multi-step tasks engage the Supervisor Agent to plan, fan out to specialized agents in parallel, synthesize, and re-route within strict step/token budgets.
4. **Unified Data Plane (PostgreSQL + pgvector):** Consolidates relational state, hybrid vector/FTS retrieval (`pgvector` + `tsvector`), persistent Knowledge Graph triples, long-term memory, and LangGraph checkpoints into PostgreSQL with strict schema separation (`app.*` vs `langgraph.*`).
5. **Independent Evolution from Reference Repo:** Improves on CiteRight's known gaps by adding a unified Redis utility (exponential backoff, rate limiting, Pub/Sub), Alembic migrations, persistent graph triples (instead of purely ephemeral regex parsing), multi-agent supervisor fan-out, and provider-agnostic LLM routing.
6. **Fail-Closed by Default:** Safety screening, tenant isolation, grounding verification (when enabled on evidence routes), and HITL approval gates all fail closed on provider errors or missing authorization.

---

## 3. Component Responsibilities

### 3.1 Frontend Responsibilities (`apps/web` — React 19 + TypeScript + Vite)
- **Workspace & Auth Shell:** Login/registration, workspace switcher, API capability discovery (`GET /v1/capabilities` — never holds LLM keys).
- **Agent & Workflow Studio:** Create/version dynamic agents (role prompt, allowed tools/MCP servers, model profile, memory/RAG toggles, grounding policy), configure workflow templates, and manage MCP server connections.
- **Knowledge Management UI:** Upload/delete documents (`PDF`, `MD`, `TXT`, `DOCX`), view ingestion status, inspect extracted KG entities/relations, and run standalone deterministic fact-checks (`/v1/check`).
- **Real-Time Execution Console:** Submit runs, consume Server-Sent Events (SSE) for token/verified-sentence streaming, live supervisor routing graph, per-agent latency timeline, citations drawer (clicking chips loads exact passage via `/v1/sources/passage`), and confidence/grounding badges.
- **HITL Approval Inbox & Inline Controls:** Render structured approval payloads (web search previews, high-risk MCP tool calls, unresolved evidence conflicts) and submit `approve`/`reject`/`edit` decisions to resume checkpointed runs.
- **Observability & Audit Views:** Browse past runs, step traces, cost/token totals, HITL audit logs, and user long-term memory inspector (view/edit/export/delete).

### 3.2 Backend / Control Plane Responsibilities (`apps/api` — FastAPI)
- **Identity, Tenancy & RBAC:** Registration/login, Argon2id password hashing, JWT issuance/refresh/revocation (Redis JTI blacklist), workspace membership and roles (`owner`, `admin`, `builder`, `viewer`).
- **Rate Limiting & Quotas:** Distributed Redis token-bucket limiting per user, workspace, and global tier; request payload size enforcement.
- **Registry CRUD & Validation:** Validate and persist dynamic agent specs, immutable version snapshots, workflow graphs, provider profiles (encrypted credentials at rest), and MCP server manifests.
- **Document & Ingestion Lifecycle:** Store raw files in object storage, enforce MIME/size/chunk quotas, create `app.documents` records (`pending`), dispatch ingestion jobs to `services/ai-engine`, expose status and deletion (cascading vector + KG + cache invalidation).
- **Execution Gateway & History:** Authorize run requests, snapshot active agent/workflow versions into `app.execution_runs`, invoke `services/ai-engine` with signed internal tokens, persist mirrored step summaries/usage/costs, and manage `app.hitl_requests`.
- **Real-Time Fan-Out:** Subscribe to Redis Pub/Sub `run_events:{run_id}` and stream normalized SSE frames to clients with `Last-Event-ID` replay support.
- **Public API Contracts:** Single external origin for web UI and inbound MCP adapter (`FastMCP`).

### 3.3 AI Execution Engine Responsibilities (`services/ai-engine` — Python + LangGraph)
- **Internal Runtime Host:** Exposes internal-only endpoints (`/internal/v1/*`) authenticated via short-lived HS256/RS256 service tokens carrying verified `tenant_id`, `user_id`, `run_id`, and scopes.
- **Multi-Provider LLM Gateway:** Unified interface over OpenAI, Groq, Anthropic, Google Gemini, and OpenAI-compatible/Ollama endpoints. Supports model aliases (e.g., `fast`, `balanced`, `reasoning`, `guard`), fallback chains, timeouts, retries, structured outputs, and normalized token/cost accounting.
- **Dynamic Agent Factory:** Compiles versioned `agent_definitions` into isolated LangGraph subgraphs/nodes at execution time, binding only explicitly allowlisted tools, scoped knowledge collections, and prompt templates.
- **Supervisor & Graph Execution:** Runs the LangGraph `StateGraph` with explicit safety, memory, supervisor planning, bounded parallel worker fan-out, retrieval, adjudication, synthesis, grounding verification, repair, evaluation, and memory-write nodes.
- **Hybrid RAG & Knowledge Graph:**
  - Ingestion: text extraction, boundary-aware chunking, embedding generation (local ONNX MiniLM-L6-v2 384d or OpenAI/configurable 1536d), FTS `tsvector` indexing, and LLM-assisted + regex triple extraction persisted to `app.kg_entities` / `app.kg_edges`.
  - Retrieval: pgvector cosine + PostgreSQL FTS/BM25 fused via Reciprocal Rank Fusion (`rrf_k=60`), balanced slot allocation between workspace shared docs and private user uploads, plus graph neighborhood / shortest-path expansion via `networkx`.
- **MCP Tool Runtime:** Managed pool of outbound MCP clients (stdio in isolated subprocess sandbox or Streamable HTTP with SSRF allowlist), enforcing per-tool timeouts, schema validation, and HITL flags for side-effecting tools.
- **Trust & Safety Pipeline:** Fail-closed moderation guard, prompt-injection quarantine on retrieved content, evidence deduplication/conflict detection, claim-level grounding verification, optional second-look re-retrieval, and fail-closed repair/abstention.
- **Checkpointing:** `AsyncPostgresSaver` bound per runtime instance inside the `langgraph` schema for durable pause/resume across restarts and horizontal replicas.

### 3.4 Database & Cache Responsibilities
| Store | Schema / Keyspace | Owner | Responsibilities |
|---|---|---|---|
| **PostgreSQL 16 + pgvector** | `app.*` | `apps/api` (write), `services/ai-engine` (scoped read/telemetry write) | Tenants, users, RBAC, agent/workflow/MCP registries, encrypted provider keys, documents, chunks (`vector` + `tsvector`), persistent KG triples, execution runs/steps, HITL records, audit logs, long-term memory, feedback. |
| **PostgreSQL 16** | `langgraph.*` | `services/ai-engine` only | LangGraph checkpoints, pending writes, blobs, interrupt payloads, migrations. |
| **Redis 7** | `rag:*`, `kg:*`, `rl:*`, `jti:*`, `run_events:*`, `lock:*` | Shared via single typed client | Retrieval cache (TTL + invalidation), distributed rate limits, JWT revocation list, SSE Pub/Sub fan-out, ingestion/consolidation locks. |
| **Object Storage** | `{tenant_id}/{document_id}/{filename}` | `apps/api` (write/delete), `services/ai-engine` (read-only) | Raw uploaded files for re-indexing and compliance export. |

---

## 4. Inter-Service Communication

| Source → Target | Protocol | Auth | Timeout / Retry Policy | Failure Mode |
|---|---|---|---|---|
| Browser → Gateway → `apps/api` | HTTPS REST + SSE (`text/event-stream`) | Bearer JWT (short-lived access) + HttpOnly refresh cookie | REST: 30s; SSE: heartbeat every 15s, auto-reconnect with `Last-Event-ID` | HTTP 401/403/429/503 with RFC 9457 Problem Details JSON |
| `apps/api` → `services/ai-engine` | Internal HTTP/1.1 or HTTP/2 JSON + SSE (cluster/private Docker network) | Signed internal service JWT (`aud=ai-engine`, 60s TTL, includes `tenant_id`, `user_id`, `run_id`) | Control ops: 10s; Execution stream: idle timeout 90s; 1 retry on idempotent connect failure | Run marked `failed` with structured `error_code`; client notified via SSE `run.error` |
| `services/ai-engine` → Redis | RESP3/TLS | Password / ACL | `connect=1.5s`, `op=1.0s`; exponential backoff circuit breaker (re-probe every 30s, never permanently disabled) | Cache miss / fail-open for RAG cache; fail-closed for distributed rate limit or fallback to in-process limiter in dev |
| `services/ai-engine` → External LLMs | HTTPS Streaming | Provider API key fetched from encrypted config / env | Per-provider timeout (e.g. 30s first token, 90s total), max 2 retries on 429/5xx with jitter | Automatic fallback to next model in alias chain |
| `services/ai-engine` → MCP Servers | stdio (sandboxed sidecar) or Streamable HTTP | Scoped env/header secret per server registration | Default 20s per tool call; no blind retry on non-idempotent tools | Tool step fails gracefully; supervisor informed to retry/abstain/escalate |
| `apps/api` ↔ `services/ai-engine` (async jobs) | Redis Stream (`jobs:ingestion`, `jobs:memory`) | Internal Redis ACL | At-least-once delivery with idempotency key + dead-letter stream (`jobs:dlq`) | Max 3 retries with backoff, then document status `failed` with user-visible error |

---

## 5. Multi-Provider LLM Architecture

```mermaid
flowchart LR
    CALLER["Supervisor / Dynamic Agent / Safety / Verifier"] --> GW["LLM Gateway\n(alias resolution)"]
    GW --> POLICY{"Routing & Budget Policy"}
    POLICY -->|primary| P1["OpenAI\n(gpt-4o-mini / gpt-4.1)"]
    POLICY -->|primary / fast| P2["Groq\n(gpt-oss-120b / safeguard)"]
    POLICY -->|reasoning / coding| P3["Anthropic\n(Claude Sonnet / Haiku)"]
    POLICY -->|multimodal / long ctx| P4["Google Gemini\n(Gemini Flash / Pro)"]
    POLICY -->|private / local| P5["Ollama / vLLM\n(OpenAI-compatible)"]
    P1 -.->|429 / 5xx fallback| P2
    P2 -.->|429 / 5xx fallback| P3
    P3 -.->|429 / 5xx fallback| P4
```

- **Capability Aliases:** Agents bind to logical profiles (`fast`, `balanced`, `reasoning`, `safety_guard`, `embedding_local`, `embedding_cloud`) rather than hard-coded vendor model names.
- **Tenant BYOK Support:** Workspaces may supply encrypted provider API keys (`app.provider_configs`), falling back to platform environment keys only if permitted by workspace policy.
- **Callback Isolation:** Internal LLM calls (supervisor routing, query rewriting, triple extraction, judge/eval) strip user-streaming callbacks so only final synthesis tokens or verified sentences appear on the client stream.

---

## 6. Deployment Topology

- **Local Development (`compose.yaml`):** `web` (nginx/Vite), `api` (`apps/api`), `ai-engine` (`services/ai-engine`), `postgres` (`pgvector/pgvector:pg16`), `redis` (`redis:7-alpine`), optional local `minio` or mounted volume for object storage.
- **Production Scaling:**
  - `web`: static CDN / nginx container (`read_only`, `cap_drop: ALL`).
  - `api`: horizontally scaled stateless FastAPI replicas behind TLS load balancer.
  - `ai-engine`: horizontally scaled workers (stateless in memory — checkpoints live in PostgreSQL, SSE events travel via Redis Pub/Sub).
  - `ingestion-worker`: dedicated worker container running the same `ai-engine` image with consumer entrypoint so heavy PDF parsing/embedding never degrades interactive chat latency.
  - **PostgreSQL 16 + pgvector:** managed HA instance with connection pooling (`PgBouncer` recommended beyond 4 replicas).
  - **Redis 7:** managed HA instance for caching, rate limiting, locks, and SSE fan-out.

---

## 7. Key Architectural Decisions (ADRs)

| ID | Decision | Rationale |
|---|---|---|
| ADR-001 | Single Python backend stack (`FastAPI` + `LangGraph`), no Spring Boot | No existing Spring Boot code in workspace; avoids polyglot overhead and duplicate auth/DTO models while preserving a clean swap boundary. |
| ADR-002 | Separate `apps/api` and `services/ai-engine` processes | Isolates untrusted LLM/MCP execution, heavy embedding CPU/RAM, and failure domains from core CRUD/auth APIs. |
| ADR-003 | PostgreSQL 16 + `pgvector` as unified primary store | Eliminates drift across SQLite + ChromaDB + separate Postgres; supports transactional deletes, tenant RLS, FTS + vector hybrid queries, and Alembic migrations. |
| ADR-004 | Persistent KG triples in PostgreSQL + on-demand NetworkX traversal | Upgrades CiteRight's ephemeral regex graph without introducing Neo4j operational overhead; Neo4j remains a future adapter behind `KnowledgeGraphStore`. |
| ADR-005 | Hybrid Deterministic-First Router + Bounded Supervisor | Combines CiteRight's low-latency, high-accuracy rule routing with dynamic multi-agent delegation and parallel fan-out for complex goals. |
| ADR-006 | Native LangGraph `interrupt()` for all HITL gates | Guarantees pause/resume survives crashes and replica restarts; checkpoint is the sole source of truth for approval state. |
| ADR-007 | Redis Pub/Sub + Stream replay for SSE | Allows any `apps/api` replica to stream events emitted by any `services/ai-engine` worker with reconnect recovery. |
