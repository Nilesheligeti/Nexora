# API Contracts — AgentForge

> **Baseline:** Greenfield API contracts for `apps/api` (public `/v1/*`) and `services/ai-engine` (internal `/internal/v1/*`).  
> **Conventions:** JSON payloads (`application/json`), UUIDv4 IDs, ISO-8601 UTC timestamps, RFC 9457 Problem Details for errors, cursor-based pagination (`?limit=50&cursor=...`).

---

## 1. Standard Error Format (RFC 9457)

```json
{
  "type": "https://agentforge.local/errors/hitl-conflict",
  "title": "Approval already decided",
  "status": 409,
  "detail": "HITL request 4f8c... was already approved by another session.",
  "error_code": "HITL_ALREADY_DECIDED",
  "correlation_id": "req_01J9XK2M8N4P"
}
```

| HTTP Status | Meaning | Common `error_code` |
|---|---|---|
| `400` | Validation / malformed spec | `VALIDATION_ERROR`, `UNSUPPORTED_FILE_TYPE` |
| `401` | Missing / expired / revoked JWT | `AUTH_REQUIRED`, `TOKEN_EXPIRED`, `TOKEN_REVOKED` |
| `403` | RBAC or workspace isolation denial | `FORBIDDEN_ROLE`, `WORKSPACE_MISMATCH` |
| `404` | Resource missing (or hidden across tenants) | `NOT_FOUND` |
| `409` | State transition conflict | `HITL_ALREADY_DECIDED`, `RUN_NOT_CANCELLABLE`, `DUPLICATE_SLUG` |
| `413` | Payload or upload limit exceeded | `FILE_TOO_LARGE`, `CHUNK_QUOTA_EXCEEDED` |
| `429` | Rate limit / demo quota exceeded | `RATE_LIMITED`, `QUOTA_EXCEEDED` |
| `503` | Downstream AI engine / provider unavailable | `AI_ENGINE_UNAVAILABLE`, `SAFETY_GUARD_UNAVAILABLE` |

---

## 2. Public Control Plane API (`apps/api` — `/v1`)

### 2.1 Ops & Discovery (Public)
| Method | Path | Purpose |
|---|---|---|
| `GET` | `/healthz` | Liveness probe (`200 {status: "ok"}`) |
| `GET` | `/readyz` | Readiness probe (verifies PostgreSQL, Redis, and AI engine health) |
| `GET` | `/metrics` | Prometheus exposition (restricted to internal/scrape network) |
| `GET` | `/v1/capabilities` | UI discovery: enabled features (grounding, KG, HITL, memory), supported provider aliases, upload limits, demo quotas — **never returns secrets** |

### 2.2 Auth & Workspaces
| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/v1/auth/register` | Public | Create user + default personal workspace; returns access JWT + HttpOnly refresh cookie |
| `POST` | `/v1/auth/login` | Public | Verify Argon2id password; issue access JWT (15m) + refresh cookie (7d) |
| `POST` | `/v1/auth/refresh` | Refresh cookie | Rotate refresh token & issue new access JWT |
| `POST` | `/v1/auth/logout` | Bearer | Revoke current access `jti` in Redis + clear refresh cookie |
| `GET` | `/v1/me` | Bearer | Current user profile & workspace memberships |
| `POST` | `/v1/workspaces` | Bearer | Create workspace (`owner` role) |
| `GET` | `/v1/workspaces/{workspace_id}/members` | `viewer+` | List members |
| `POST` | `/v1/workspaces/{workspace_id}/members` | `admin+` | Invite / assign role |

### 2.3 LLM Providers & MCP Registry
| Method | Path | Min Role | Purpose |
|---|---|---|---|
| `GET` | `/v1/workspaces/{ws}/providers` | `builder+` | List configured providers (**masked key fingerprint only**) |
| `POST` | `/v1/workspaces/{ws}/providers` | `admin+` | Register/update BYOK provider config (key encrypted immediately) |
| `DELETE` | `/v1/workspaces/{ws}/providers/{id}` | `admin+` | Remove provider config |
| `GET` | `/v1/workspaces/{ws}/mcp-servers` | `builder+` | List MCP servers, health, discovered tools, policies |
| `POST` | `/v1/workspaces/{ws}/mcp-servers` | `admin+` | Register MCP server (`stdio` registered binary or allowlisted `streamable_http`) |
| `POST` | `/v1/workspaces/{ws}/mcp-servers/{id}/sync` | `admin+` | Trigger tool discovery via AI engine & update `discovered_tools` |
| `PATCH` | `/v1/workspaces/{ws}/mcp-servers/{id}` | `admin+` | Update tool risk/approval policies or enable/disable |
| `DELETE` | `/v1/workspaces/{ws}/mcp-servers/{id}` | `admin+` | Unregister MCP server |

### 2.4 Dynamic Agents & Workflows
| Method | Path | Min Role | Purpose |
|---|---|---|---|
| `GET` | `/v1/workspaces/{ws}/agents` | `viewer+` | List agents + active version summary |
| `POST` | `/v1/workspaces/{ws}/agents` | `builder+` | Create agent definition + initial version `v1` |
| `GET` | `/v1/workspaces/{ws}/agents/{agent_id}` | `viewer+` | Fetch agent + version history |
| `POST` | `/v1/workspaces/{ws}/agents/{agent_id}/versions` | `builder+` | Publish immutable new version (validates tool allowlist, schema, model alias) |
| `POST` | `/v1/workspaces/{ws}/agents/{agent_id}/activate` | `builder+` | Point `active_version_id` to a specified version (rollback-safe) |
| `DELETE` | `/v1/workspaces/{ws}/agents/{agent_id}` | `admin+` | Archive agent (preserves historical runs pinned to old versions) |
| `GET` / `POST` | `/v1/workspaces/{ws}/workflows` | `viewer+` / `builder+` | List or create declarative workflow graphs |
| `POST` | `/v1/workspaces/{ws}/workflows/{id}/versions` | `builder+` | Publish immutable workflow graph version (DAG validation prevents unguarded cycles) |

**Sample `POST /v1/workspaces/{ws}/agents` Request:**
```json
{
  "slug": "policy-analyst",
  "name": "Policy Analyst",
  "description": "Answers compliance questions strictly from workspace policies with citations.",
  "agent_type": "specialist",
  "initial_version": {
    "system_prompt": "Cite policy section and page for every compliance requirement.",
    "model_alias": "balanced",
    "temperature": 0.1,
    "max_steps": 4,
    "allowed_tools": ["rag", "kg"],
    "mcp_server_ids": [],
    "rag_config": {"enabled": true, "scope": "workspace_and_mine", "top_k": 6},
    "grounding_enabled": true
  }
}
```

### 2.5 Documents, RAG, Knowledge Graph & Fact Check
| Method | Path | Min Role | Purpose |
|---|---|---|---|
| `POST` | `/v1/workspaces/{ws}/documents` | `builder+` | Multipart upload (`.pdf`, `.md`, `.txt`, `.docx`); returns `202` with `status: "pending"` |
| `GET` | `/v1/workspaces/{ws}/documents` | `viewer+` | List accessible docs (workspace-shared + caller's private uploads) |
| `GET` | `/v1/workspaces/{ws}/documents/{id}` | `viewer+` | Status, page/chunk count, error details |
| `DELETE` | `/v1/workspaces/{ws}/documents/{id}` | Owner or `admin+` | Delete document, chunks, KG edges, blob, and Redis cache |
| `GET` | `/v1/workspaces/{ws}/sources/passage` | `viewer+` | Fetch exact chunk text (`?document_id=...&page=...&chunk_index=...`) for citation drawer |
| `GET` | `/v1/workspaces/{ws}/kg/entities` | `viewer+` | Search/explore extracted entities & edges (`?q=...&limit=30`) |
| `POST` | `/v1/workspaces/{ws}/check` | `viewer+` | Deterministic claim-level answer check against accessible docs (no LLM cost) |

### 2.6 Execution Runs, Real-Time Streaming & HITL
| Method | Path | Min Role | Purpose |
|---|---|---|---|
| `GET` | `/v1/workspaces/{ws}/threads` | `viewer+` | List caller's threads |
| `GET` | `/v1/workspaces/{ws}/threads/{thread_id}/messages` | Owner | Ordered messages + citations |
| `POST` | `/v1/workspaces/{ws}/runs` | `viewer+` | Start execution run; returns `202 Accepted` with `run_id`, `thread_id`, `stream_url` |
| `GET` | `/v1/runs/{run_id}` | Owner or `admin+` | Full run summary, grounding/evidence reports, usage, cost |
| `GET` | `/v1/runs/{run_id}/steps` | Owner or `admin+` | Detailed node-by-node execution trace & latency breakdown |
| `GET` | `/v1/runs/{run_id}/events` | Owner or `admin+` | **SSE stream** (`Last-Event-ID` header supported for replay) |
| `POST` | `/v1/runs/{run_id}/cancel` | Owner or `admin+` | Request graceful cancellation of active/paused run |
| `POST` | `/v1/runs/{run_id}/feedback` | Owner | Submit thumbs up/down (`rating: 1 | -1`, optional `comment`) |
| `GET` | `/v1/workspaces/{ws}/hitl` | `viewer+` | List caller's pending/historical HITL approvals (`?status=PENDING`) |
| `POST` | `/v1/hitl/{hitl_id}/decision` | Requested user or `admin+` | Submit approval decision to resume checkpointed run |

**Sample `POST /v1/workspaces/{ws}/runs` Request:**
```json
{
  "thread_id": null,
  "query": "Compare EU AI Act high-risk obligations against our internal policy PDF.",
  "mode": "auto",
  "agent_id": null,
  "workflow_id": null,
  "options": {
    "grounding_enabled": true,
    "evidence_quality_enabled": true,
    "web_hitl_enabled": true,
    "model_alias": "balanced",
    "max_steps": 12
  }
}
```

**Sample `POST /v1/hitl/{hitl_id}/decision` Request:**
```json
{
  "action": "approve",
  "reason": "Search scope looks relevant and safe.",
  "edited_payload": null
}
```
(`action` enum: `"approve" | "reject" | "edit"`.)

### 2.7 Memory & Audit
| Method | Path | Min Role | Purpose |
|---|---|---|---|
| `GET` / `POST` | `/v1/workspaces/{ws}/memories` | Owner | List or manually add user memory |
| `GET` | `/v1/workspaces/{ws}/memories/search` | Owner | Search active memories |
| `PATCH` / `DELETE` | `/v1/workspaces/{ws}/memories/{id}` | Owner | Update or tombstone memory |
| `GET` | `/v1/workspaces/{ws}/memories/export` | Owner | Export personal memories (JSON) |
| `GET` | `/v1/workspaces/{ws}/audit-logs` | `admin+` | Paginated security/change audit log |

---

## 3. Internal AI Engine API (`services/ai-engine` — `/internal/v1`)

> **Network Policy:** Not routed by the public reverse proxy. Accessible only from `apps/api` and internal health monitors. Every request requires a short-lived signed internal JWT (`Authorization: Bearer <service_jwt>`, `aud=ai-engine`, TTL `60s`).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/internal/v1/healthz` | Runtime, PG checkpointer, Redis, and provider readiness |
| `POST` | `/internal/v1/runs` | Accept run execution request (`run_id`, pinned versions, workspace policy, limits); emits events to Redis `run_events:{run_id}` |
| `POST` | `/internal/v1/runs/{run_id}/resume` | Resume checkpointed LangGraph run via `Command(resume=decision_payload)` |
| `POST` | `/internal/v1/runs/{run_id}/cancel` | Set cooperative cancellation flag & abort active LLM/MCP tasks |
| `POST` | `/internal/v1/check` | Execute deterministic claim-level answer check against workspace docs |
| `POST` | `/internal/v1/mcp/discover` | Connect to a registered MCP server and return validated tool JSON schemas |
| `POST` | `/internal/v1/providers/probe` | Validate provider credentials & model alias latency |

**Async Queue Events (Redis Streams — consumed by `ingestion-worker`):**
- `jobs:ingestion` — `{job_id, workspace_id, document_id, storage_key, mime_type, visibility, owner_user_id, embedding_profile, idempotency_key}`
- `jobs:memory_consolidate` — `{workspace_id, user_id, idempotency_key}`

---

## 4. Inbound MCP Server Contract (`FastMCP` Adapter)

Optional sidecar process (`stdio` or authenticated HTTP) allowing external MCP clients (Claude Desktop, Cursor, Claude Code) to access AgentForge safely via a scoped workspace API token:
- `search_documents(query: str, limit: int = 5)` → ranked chunks with `document_id`, `file_name`, `page`, `text`.
- `check_answer(answer: str, question: str = "")` → claim-by-claim `supported | unsupported | contradicted` verdict + `verified_answer`.
- `list_documents()` → accessible workspace + user-owned documents.
- `run_agent(agent_slug: str, query: str)` → triggers an AgentForge run (respecting HITL: returns `WAITING_HITL` with approval URL instead of bypassing gates).
