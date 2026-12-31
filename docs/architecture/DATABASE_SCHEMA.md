# Database Schema — AgentForge (PostgreSQL 16 + pgvector)

> **Baseline:** Greenfield schema managed exclusively via **Alembic** migrations (replacing CiteRight's raw `CREATE TABLE IF NOT EXISTS` approach).  
> **Schema Isolation:**
> - `app` schema — owned by Control Plane (`apps/api`).
> - `langgraph` schema — owned exclusively by AI Execution Engine (`services/ai-engine`, `langgraph-checkpoint-postgres`).
> - **Extensions required:** `pgcrypto` (UUID generation), `vector` (`pgvector`), `pg_trgm` (optional fuzzy name search).

---

## 1. Entity-Relationship Diagram

```mermaid
erDiagram
    WORKSPACES ||--o{ WORKSPACE_MEMBERS : has
    USERS ||--o{ WORKSPACE_MEMBERS : joins
    WORKSPACES ||--o{ PROVIDER_CONFIGS : configures
    WORKSPACES ||--o{ MCP_SERVERS : registers
    WORKSPACES ||--o{ AGENT_DEFINITIONS : owns
    AGENT_DEFINITIONS ||--o{ AGENT_VERSIONS : snapshots
    WORKSPACES ||--o{ WORKFLOW_DEFINITIONS : owns
    WORKFLOW_DEFINITIONS ||--o{ WORKFLOW_VERSIONS : snapshots
    WORKSPACES ||--o{ DOCUMENTS : stores
    DOCUMENTS ||--o{ DOCUMENT_CHUNKS : splits_into
    DOCUMENTS ||--o{ KG_EDGES : evidences
    WORKSPACES ||--o{ KG_ENTITIES : contains
    KG_ENTITIES ||--o{ KG_EDGES : source_target
    WORKSPACES ||--o{ THREADS : scopes
    USERS ||--o{ THREADS : owns
    THREADS ||--o{ MESSAGES : contains
    THREADS ||--o{ EXECUTION_RUNS : executes
    WORKFLOW_VERSIONS ||--o{ EXECUTION_RUNS : drives
    EXECUTION_RUNS ||--o{ EXECUTION_STEPS : traces
    EXECUTION_RUNS ||--o{ HITL_REQUESTS : pauses_for
    EXECUTION_RUNS ||--o{ FEEDBACK : receives
    WORKSPACES ||--o{ MEMORIES : isolates
    USERS ||--o{ MEMORIES : owns
    WORKSPACES ||--o{ AUDIT_LOGS : logs
```

---

## 2. Core Identity, Tenancy & Provider Tables (`app` schema)

```sql
CREATE SCHEMA IF NOT EXISTS app;
CREATE SCHEMA IF NOT EXISTS langgraph;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- 2.1 Users
CREATE TABLE app.users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    password_hash   TEXT NOT NULL,                  -- Argon2id hash
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    is_superadmin   BOOLEAN NOT NULL DEFAULT FALSE,
    last_login_at   TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2.2 Workspaces (tenant isolation boundary)
CREATE TABLE app.workspaces (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    slug            TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    settings        JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Example settings: web_hitl_enabled, grounding_enabled, memory_enabled,
    -- default_model_alias, allow_platform_keys, max_steps_per_run, max_upload_bytes
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2.3 Workspace Memberships & RBAC
CREATE TABLE app.workspace_members (
    workspace_id    UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    user_id         UUID NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'builder', 'viewer')),
    joined_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (workspace_id, user_id)
);

-- 2.4 Multi-Provider LLM Configs (BYOK encrypted at rest)
CREATE TABLE app.provider_configs (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    provider            TEXT NOT NULL CHECK (provider IN ('openai', 'groq', 'anthropic', 'gemini', 'ollama', 'openai_compatible')),
    display_name        TEXT NOT NULL,
    base_url            TEXT,
    encrypted_api_key   BYTEA,                      -- AES-256-GCM envelope encrypted
    key_version         TEXT NOT NULL,              -- KMS / master key ID
    model_aliases       JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Example: {"fast": "gpt-4o-mini", "reasoning": "claude-3-7-sonnet", "guard": "openai/gpt-oss-safeguard-20b"}
    is_enabled          BOOLEAN NOT NULL DEFAULT TRUE,
    created_by          UUID REFERENCES app.users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workspace_id, provider, display_name)
);
```

---

## 3. Dynamic Agents, Workflows & MCP Registry

```sql
-- 3.1 MCP Servers
CREATE TABLE app.mcp_servers (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    name                TEXT NOT NULL,
    transport           TEXT NOT NULL CHECK (transport IN ('stdio', 'streamable_http')),
    endpoint_or_cmd     TEXT NOT NULL,              -- URL (allowlisted) or registered binary key
    args                JSONB NOT NULL DEFAULT '[]'::jsonb,
    encrypted_secrets   BYTEA,                      -- AES-256-GCM encrypted env/auth headers
    key_version         TEXT,
    discovered_tools    JSONB NOT NULL DEFAULT '[]'::jsonb,
    tool_policies       JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Example: {"delete_ticket": {"risk_level": "high", "requires_approval": true}}
    is_enabled          BOOLEAN NOT NULL DEFAULT TRUE,
    health_status       TEXT NOT NULL DEFAULT 'unknown' CHECK (health_status IN ('unknown', 'healthy', 'degraded', 'disabled')),
    last_checked_at     TIMESTAMPTZ,
    created_by          UUID REFERENCES app.users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workspace_id, name)
);

-- 3.2 Dynamic Agent Definitions (mutable pointer)
CREATE TABLE app.agent_definitions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    slug                TEXT NOT NULL,
    name                TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    agent_type          TEXT NOT NULL CHECK (agent_type IN ('specialist', 'supervisor', 'router', 'custom')),
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('draft', 'active', 'archived')),
    active_version_id   UUID,                       -- FK added after agent_versions creation
    created_by          UUID REFERENCES app.users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workspace_id, slug)
);

-- 3.3 Immutable Agent Versions (pinned on every run for reproducibility)
CREATE TABLE app.agent_versions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id            UUID NOT NULL REFERENCES app.agent_definitions(id) ON DELETE CASCADE,
    version_number      INTEGER NOT NULL,
    system_prompt       TEXT NOT NULL,
    model_alias         TEXT NOT NULL DEFAULT 'balanced',
    temperature         REAL NOT NULL DEFAULT 0.2 CHECK (temperature >= 0 AND temperature <= 2),
    max_steps           INTEGER NOT NULL DEFAULT 4 CHECK (max_steps BETWEEN 1 AND 20),
    allowed_tools       JSONB NOT NULL DEFAULT '[]'::jsonb,      -- ["rag", "kg", "web_search", "math"]
    mcp_server_ids      UUID[] NOT NULL DEFAULT '{}'::uuid[],
    mcp_tool_allowlist  JSONB NOT NULL DEFAULT '{}'::jsonb,      -- {"<server_id>": ["tool_a"]}
    rag_config          JSONB NOT NULL DEFAULT '{}'::jsonb,      -- {"enabled": true, "scope": "all", "top_k": 6}
    hitl_policy         JSONB NOT NULL DEFAULT '{}'::jsonb,
    grounding_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    output_schema       JSONB,                                    -- Optional JSON Schema for structured output
    checksum            TEXT NOT NULL,                            -- SHA-256 of canonical spec
    created_by          UUID REFERENCES app.users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (agent_id, version_number)
);

ALTER TABLE app.agent_definitions
    ADD CONSTRAINT fk_agent_active_version
    FOREIGN KEY (active_version_id) REFERENCES app.agent_versions(id);

-- 3.4 Workflow Definitions & Immutable Versions
CREATE TABLE app.workflow_definitions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    slug                TEXT NOT NULL,
    name                TEXT NOT NULL,
    description         TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('draft', 'active', 'archived')),
    active_version_id   UUID,
    created_by          UUID REFERENCES app.users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workspace_id, slug)
);

CREATE TABLE app.workflow_versions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workflow_id         UUID NOT NULL REFERENCES app.workflow_definitions(id) ON DELETE CASCADE,
    version_number      INTEGER NOT NULL,
    graph_spec          JSONB NOT NULL,
    -- Nodes, conditional edges, supervisor settings, HITL gates, agent_version_id pins
    created_by          UUID REFERENCES app.users(id),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workflow_id, version_number)
);

ALTER TABLE app.workflow_definitions
    ADD CONSTRAINT fk_workflow_active_version
    FOREIGN KEY (active_version_id) REFERENCES app.workflow_versions(id);
```

---

## 4. Knowledge Base: Hybrid RAG & Persistent Knowledge Graph

```sql
-- 4.1 Documents
CREATE TABLE app.documents (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    owner_user_id       UUID REFERENCES app.users(id) ON DELETE SET NULL,
    visibility          TEXT NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'workspace')),
    file_name           TEXT NOT NULL,
    mime_type           TEXT NOT NULL,
    storage_key         TEXT NOT NULL,              -- Object storage path
    file_sha256         TEXT NOT NULL,
    size_bytes          BIGINT NOT NULL,
    embedding_profile   TEXT NOT NULL DEFAULT 'local_minilm_384',
    status              TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'indexing', 'ready', 'failed', 'deleting')),
    page_count          INTEGER,
    chunk_count         INTEGER NOT NULL DEFAULT 0,
    error_message       TEXT,
    metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_documents_ws_vis ON app.documents(workspace_id, visibility, owner_user_id, status);
CREATE INDEX idx_documents_sha ON app.documents(workspace_id, file_sha256);

-- 4.2 Document Chunks (Hybrid Vector + Full-Text Search)
-- Note: Dual-dimension strategy — keep separate columns or embedding_profile partition tables
-- if mixing 384d (local MiniLM) and 1536d (OpenAI) within one deployment.
CREATE TABLE app.document_chunks (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id         UUID NOT NULL REFERENCES app.documents(id) ON DELETE CASCADE,
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    owner_user_id       UUID,
    visibility          TEXT NOT NULL CHECK (visibility IN ('private', 'workspace')),
    page_number         INTEGER NOT NULL DEFAULT 1,
    chunk_index         INTEGER NOT NULL,
    content             TEXT NOT NULL,
    content_tsv         TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    embedding_384       vector(384),                -- Default local ONNX all-MiniLM-L6-v2
    embedding_1536      vector(1536),               -- Optional cloud embedding (text-embedding-3-small)
    token_count         INTEGER NOT NULL DEFAULT 0,
    metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_chunks_ws_filter ON app.document_chunks(workspace_id, visibility, owner_user_id);
CREATE INDEX idx_chunks_doc ON app.document_chunks(document_id, page_number, chunk_index);
CREATE INDEX idx_chunks_tsv ON app.document_chunks USING GIN (content_tsv);
CREATE INDEX idx_chunks_vec_384 ON app.document_chunks USING hnsw (embedding_384 vector_cosine_ops);
CREATE INDEX idx_chunks_vec_1536 ON app.document_chunks USING hnsw (embedding_1536 vector_cosine_ops);

-- 4.3 Persistent Knowledge Graph Entities & Edges
CREATE TABLE app.kg_entities (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    visibility          TEXT NOT NULL CHECK (visibility IN ('private', 'workspace')),
    owner_user_id       UUID,
    normalized_name     TEXT NOT NULL,
    display_name        TEXT NOT NULL,
    entity_type         TEXT NOT NULL DEFAULT 'concept',
    mention_count       INTEGER NOT NULL DEFAULT 1,
    metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workspace_id, visibility, owner_user_id, normalized_name)
);
CREATE INDEX idx_kg_entities_lookup ON app.kg_entities(workspace_id, normalized_name);

CREATE TABLE app.kg_edges (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    document_id         UUID NOT NULL REFERENCES app.documents(id) ON DELETE CASCADE,
    chunk_id            UUID REFERENCES app.document_chunks(id) ON DELETE CASCADE,
    source_entity_id    UUID NOT NULL REFERENCES app.kg_entities(id) ON DELETE CASCADE,
    target_entity_id    UUID NOT NULL REFERENCES app.kg_entities(id) ON DELETE CASCADE,
    predicate           TEXT NOT NULL,
    weight              INTEGER NOT NULL DEFAULT 1,
    confidence          REAL NOT NULL DEFAULT 0.7 CHECK (confidence BETWEEN 0 AND 1),
    extractor           TEXT NOT NULL CHECK (extractor IN ('regex', 'llm')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_kg_edges_src ON app.kg_edges(workspace_id, source_entity_id);
CREATE INDEX idx_kg_edges_tgt ON app.kg_edges(workspace_id, target_entity_id);
CREATE INDEX idx_kg_edges_doc ON app.kg_edges(document_id);
```

---

## 5. Threads, Execution History, HITL, Memory & Audit

```sql
-- 5.1 Conversation Threads & Messages
CREATE TABLE app.threads (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    user_id             UUID NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    title               TEXT NOT NULL DEFAULT 'New Conversation',
    pinned_agent_id     UUID REFERENCES app.agent_definitions(id) ON DELETE SET NULL,
    pinned_workflow_id  UUID REFERENCES app.workflow_definitions(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_threads_user ON app.threads(workspace_id, user_id, updated_at DESC);

CREATE TABLE app.messages (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id           UUID NOT NULL REFERENCES app.threads(id) ON DELETE CASCADE,
    run_id              UUID,                       -- Links assistant/user message to execution run
    role                TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content             TEXT NOT NULL,
    citations           JSONB NOT NULL DEFAULT '[]'::jsonb,
    metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_messages_thread ON app.messages(thread_id, created_at ASC);

-- 5.2 Execution Runs & Step Traces
CREATE TABLE app.execution_runs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id            UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    thread_id               UUID NOT NULL REFERENCES app.threads(id) ON DELETE CASCADE,
    user_id                 UUID NOT NULL REFERENCES app.users(id),
    workflow_version_id     UUID REFERENCES app.workflow_versions(id),
    agent_version_id        UUID REFERENCES app.agent_versions(id),
    status                  TEXT NOT NULL CHECK (status IN ('QUEUED', 'RUNNING', 'WAITING_HITL', 'VERIFYING', 'COMPLETED', 'CANCELLED', 'FAILED')),
    input_query             TEXT NOT NULL,
    final_response          TEXT,
    route                   TEXT,
    grounding_action        TEXT CHECK (grounding_action IN ('pass', 'repair', 'abstain', 'not_required')),
    grounding_report        JSONB,
    evidence_quality_report JSONB,
    evaluation_score        INTEGER CHECK (evaluation_score BETWEEN 0 AND 100),
    evaluation_report       TEXT,
    tokens_prompt           INTEGER NOT NULL DEFAULT 0,
    tokens_completion       INTEGER NOT NULL DEFAULT 0,
    cost_usd                NUMERIC(12, 6) NOT NULL DEFAULT 0,
    error_code              TEXT,
    error_message           TEXT,
    correlation_id          TEXT NOT NULL,
    started_at              TIMESTAMPTZ,
    completed_at            TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_runs_ws_status ON app.execution_runs(workspace_id, status, created_at DESC);
CREATE INDEX idx_runs_thread ON app.execution_runs(thread_id, created_at DESC);

CREATE TABLE app.execution_steps (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id              UUID NOT NULL REFERENCES app.execution_runs(id) ON DELETE CASCADE,
    step_number         INTEGER NOT NULL,
    node_name           TEXT NOT NULL,
    agent_ref           TEXT,                       -- built-in name or agent_version_id
    model_used          TEXT,
    provider_used       TEXT,
    status              TEXT NOT NULL CHECK (status IN ('running', 'completed', 'skipped', 'failed', 'interrupted')),
    latency_ms          NUMERIC(10, 2) NOT NULL DEFAULT 0,
    tokens_in           INTEGER NOT NULL DEFAULT 0,
    tokens_out          INTEGER NOT NULL DEFAULT 0,
    fallback_used       BOOLEAN NOT NULL DEFAULT FALSE,
    input_summary       JSONB,
    output_summary      JSONB,
    error_message       TEXT,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ
);
CREATE INDEX idx_steps_run ON app.execution_steps(run_id, step_number ASC);

-- 5.3 HITL Approval Requests & Audit
CREATE TABLE app.hitl_requests (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id              UUID NOT NULL REFERENCES app.execution_runs(id) ON DELETE CASCADE,
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    requested_for_user  UUID NOT NULL REFERENCES app.users(id),
    kind                TEXT NOT NULL CHECK (kind IN ('web_search_approval', 'mcp_tool_approval', 'evidence_conflict', 'workflow_gate')),
    risk_level          TEXT NOT NULL CHECK (risk_level IN ('low', 'medium', 'high', 'critical')),
    summary             TEXT NOT NULL,
    preview_payload     JSONB NOT NULL,
    status              TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'EDITED', 'EXPIRED')),
    decided_by          UUID REFERENCES app.users(id),
    decision_reason     TEXT,
    edited_payload      JSONB,
    expires_at          TIMESTAMPTZ NOT NULL,
    decided_at          TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_hitl_pending ON app.hitl_requests(workspace_id, requested_for_user, status, expires_at);

-- 5.4 Tenant-Isolated Long-Term Memory
CREATE TABLE app.memories (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    user_id             UUID NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    memory_type         TEXT NOT NULL CHECK (memory_type IN ('episodic', 'semantic', 'preference', 'procedural')),
    subject             TEXT NOT NULL,
    content             TEXT NOT NULL,
    normalized_key      TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'quarantined', 'superseded', 'tombstoned')),
    confidence          REAL NOT NULL DEFAULT 0.8,
    importance          REAL NOT NULL DEFAULT 0.5,
    trust_score         REAL NOT NULL DEFAULT 0.8,
    provenance          TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1,
    supersedes_id       UUID REFERENCES app.memories(id) ON DELETE SET NULL,
    integrity_hmac      TEXT NOT NULL,
    expires_at          TIMESTAMPTZ,
    use_count           INTEGER NOT NULL DEFAULT 0,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_memories_owner ON app.memories(workspace_id, user_id, status, memory_type);

-- 5.5 Feedback & Security Audit Logs
CREATE TABLE app.feedback (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id              UUID NOT NULL REFERENCES app.execution_runs(id) ON DELETE CASCADE,
    workspace_id        UUID NOT NULL REFERENCES app.workspaces(id) ON DELETE CASCADE,
    user_id             UUID NOT NULL REFERENCES app.users(id),
    rating              SMALLINT NOT NULL CHECK (rating IN (-1, 1)),
    comment             TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE app.audit_logs (
    id                  BIGSERIAL PRIMARY KEY,
    workspace_id        UUID REFERENCES app.workspaces(id) ON DELETE SET NULL,
    actor_user_id       UUID REFERENCES app.users(id) ON DELETE SET NULL,
    action              TEXT NOT NULL,              -- e.g. agent.version_created, hitl.approved, doc.deleted
    resource_type       TEXT NOT NULL,
    resource_id         TEXT,
    ip_address          INET,
    details             JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_audit_ws_time ON app.audit_logs(workspace_id, created_at DESC);
```

---

## 6. AI Engine Checkpointer Schema (`langgraph`)

Managed exclusively by `langgraph-checkpoint-postgres` (`AsyncPostgresSaver.setup()`):
- `langgraph.checkpoint_migrations`
- `langgraph.checkpoints` (keyed by `thread_id`, `checkpoint_ns`, `checkpoint_id`)
- `langgraph.checkpoint_blobs` (typed JSON channel values)
- `langgraph.checkpoint_writes` (pending writes & native `interrupt()` payloads)

**Database Role Separation:**
- `api_db_user`: full DML on `app.*`, **no access** to `langgraph.*`.
- `ai_engine_db_user`: full DML on `langgraph.*`; read-only on `app.agent_versions`, `app.workflow_versions`, `app.provider_configs`, `app.mcp_servers`, `app.document_chunks`, `app.kg_*`; scoped write on `app.execution_steps`, `app.memories`, and `app.documents` (status/chunks during ingestion).

---

## 7. Row-Level Security (Defense in Depth) & Retention

- **RLS Policy:** Enable PostgreSQL Row-Level Security on `documents`, `document_chunks`, `kg_entities`, `kg_edges`, `threads`, `execution_runs`, `hitl_requests`, and `memories` using transaction-local session variables (`SET LOCAL app.current_workspace_id = '...'`, `app.current_user_id = '...'`).
- **Retention:**
  - `langgraph.checkpoints`: prune closed runs older than 30 days (configurable per workspace).
  - `app.execution_steps`: 90-day hot retention; archive/summarize older traces.
  - `app.audit_logs`: append-only, minimum 1-year retention.
  - `app.documents` deletion: hard-delete cascades chunks, KG edges (and orphan entities), object storage blob, and invalidates Redis cache keys.
