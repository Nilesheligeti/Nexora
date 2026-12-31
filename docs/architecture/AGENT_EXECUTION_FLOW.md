# Agent Execution Flow — AgentForge LangGraph Runtime

> **Baseline:** Greenfield architecture incorporating and extending concepts from [REFERENCE_ANALYSIS.md](../REFERENCE_ANALYSIS.md). No existing AgentForge application code is modified.

---

## 1. End-to-End Orchestration Graph

The runtime graph combines **explicit trust-and-safety guardrails** (adopted independently from CiteRight's ADR-001) with a **dynamic Supervisor Agent** capable of delegating to both built-in specialists and user-created dynamic agents, including bounded parallel fan-out.

```mermaid
flowchart TD
    START([Run Submitted]) --> INIT["load_context_node\n(snapshot specs, workspace policy, limits)"]
    INIT --> SAFETY["safety_node\n(fail-closed moderation + injection screen)"]

    SAFETY -->|unsafe or guard error| ABSTAIN["final_response_node\n(refusal message)"]
    SAFETY -->|safe| MEM_READ["memory_retrieval_node\n(tenant-scoped, untrusted context)"]
    MEM_READ --> FAST_GATE["deterministic_router_node\n(greeting / math / explicit agent / local: prefix / follow-up)"]

    FAST_GATE -->|needs_rewrite| REWRITE["query_rewriter_node"]
    REWRITE --> FAST_GATE
    FAST_GATE -->|clarify| CLARIFY["clarification_node"] --> EVAL["evaluation_node"]
    FAST_GATE -->|direct_chat| RESP["synthesis_node"]
    FAST_GATE -->|single_specialist| HITL_CHK{"requires_hitl?"}
    FAST_GATE -->|complex / multi_step / default| SUP["supervisor_planner_node\n(create/update task DAG)"]

    SUP -->|delegate 1..N independent tasks| HITL_CHK
    SUP -->|plan_complete| ADJ["evidence_adjudication_node\n(dedupe, freshness, injection quarantine, conflicts)"]
    SUP -->|budget_exhausted| ADJ

    HITL_CHK -->|yes| HITL["hitl_gate_node\n(LangGraph interrupt() + checkpoint)"]
    HITL -->|approved / edited| DISPATCH["worker_dispatcher_node\n(bounded parallel fan-out)"]
    HITL -->|rejected| SUP_REJ["supervisor_on_reject_node"]
    SUP_REJ -->|replan or abort| ABSTAIN

    HITL_CHK -->|no| DISPATCH

    subgraph Workers["Worker Execution Pool (Built-in + Dynamic Agents)"]
        W_RAG["rag_agent\n(pgvector + FTS + RRF)"]
        W_KG["knowledge_graph_agent\n(PG triples + NetworkX path)"]
        W_WEB["web_search_agent\n(Tavily / fallback)"]
        W_MATH["math_agent\n(AST / numexpr sandbox)"]
        W_MCP["mcp_tool_agent\n(allowlisted MCP tools)"]
        W_DYN["dynamic_agent_runner\n(compiled from app.agent_versions)"]
    end

    DISPATCH --> W_RAG
    DISPATCH --> W_KG
    DISPATCH --> W_WEB
    DISPATCH --> W_MATH
    DISPATCH --> W_MCP
    DISPATCH --> W_DYN

    W_RAG --> JOIN["result_aggregator_node\n(merge artifacts, usage, citations)"]
    W_KG --> JOIN
    W_WEB --> JOIN
    W_MATH --> JOIN
    W_MCP --> JOIN
    W_DYN --> JOIN

    JOIN -->|more steps & budget left| SUP
    JOIN -->|workflow_complete| ADJ

    ADJ --> RESP
    RESP -->|grounding required| GV["grounding_verifier_node\n(claim & citation check)"]
    RESP -->|grounding off| EVAL
    GV -->|pass| EVAL
    GV -->|repair needed & second_look enabled| SL["second_look_node\n(targeted re-retrieval, max 1x)"]
    SL --> GR["grounding_repair_node\n(strip unsupported or abstain)"]
    GV -->|repair / abstain| GR
    GR --> EVAL

    ABSTAIN --> EVAL
    EVAL --> MEM_WRITE["memory_write_node\n(opt-in, PII-redacted, signed)"]
    MEM_WRITE --> DONE([Run Completed])
```

---

## 2. Canonical Graph State (`OrchestratorState`)

All checkpointed state uses **strictly JSON-serializable structures** (Pydantic dicts / primitives) so `AsyncPostgresSaver` never relies on unsafe pickle deserialization.

```python
# Architectural contract only (not implementation code)
OrchestratorState = {
    # Identity & execution metadata (immutable per run)
    "run_id": str,
    "tenant_id": str,
    "user_id": str,
    "thread_id": str,
    "workflow_mode": Literal["auto", "single_agent", "workflow_graph"],
    "pinned_agent_version_id": str | None,

    # Budget & safety controls
    "step_count": int,
    "max_steps": int,                  # default 12, workspace cap 25
    "max_parallel_workers": int,       # default 4
    "max_tokens": int,
    "tokens_used": int,
    "cost_usd": float,
    "safety": dict,                    # {assessment, categories, fallback_used, error}
    "safety_blocked": bool,

    # Conversation & routing
    "messages": list[dict],            # LangGraph message reducer
    "query": str,
    "rewritten_query": str | None,
    "rewrite_done": bool,
    "route": str,                      # direct_chat | rag | kg | web | math | mcp | dynamic | supervisor | clarify
    "route_confidence": float,
    "route_reason": str,

    # Supervisor plan & delegation tracking
    "plan": list[dict],                # [{task_id, agent_ref, goal, depends_on, status, output_ref}]
    "active_batch": list[dict],        # Tasks currently dispatched via Send()
    "artifacts": list[dict],           # Structured worker outputs tagged with provenance & agent_version_id
    "supervisor_iteration": int,
    "max_supervisor_iterations": int,  # default 5

    # Memory & evidence
    "memory_context": str,
    "memory_receipts": list[dict],
    "raw_evidence": list[dict],        # Typed EvidenceItem list from RAG / KG / Web / MCP
    "adjudicated_evidence": list[dict],
    "evidence_quality_report": dict,

    # HITL state
    "pending_hitl": dict | None,       # {hitl_id, kind, summary, preview_payload, risk_level}
    "hitl_history": list[dict],        # Decisions recorded for this run

    # Output, grounding & evaluation
    "final_response": str,
    "citations": list[dict],           # [{source_id, type, title, page, url, snippet_ref}]
    "grounding_report": dict,
    "grounding_action": Literal["pass", "repair", "abstain", "not_required"],
    "second_look_used": bool,
    "evaluation_score": int,
    "evaluation_report": str,

    # Trace & telemetry
    "trace_steps": list[dict],         # [{step, node, agent_ref, started_at, latency_ms, tokens, status}]
    "errors": list[dict],              # Non-fatal recoverable errors reported to supervisor
}
```

---

## 3. Execution Lifecycle State Machine

```mermaid
stateDiagram-v2
    [*] --> QUEUED: POST /v1/runs
    QUEUED --> RUNNING: AI Engine claims run
    RUNNING --> WAITING_HITL: LangGraph interrupt() persisted
    WAITING_HITL --> RUNNING: POST /v1/hitl/{id}/decision (approve / edit)
    WAITING_HITL --> CANCELLED: Rejected (abort policy) or expired TTL
    RUNNING --> CANCELLED: User cancel signal
    RUNNING --> VERIFYING: Synthesis complete, grounding active
    VERIFYING --> COMPLETED: pass / repaired / abstained cleanly
    RUNNING --> COMPLETED: grounding disabled & evaluation finished
    RUNNING --> FAILED: Unrecoverable error or budget/timeout exceeded
    VERIFYING --> FAILED: Internal verifier crash (fail-closed)
    COMPLETED --> [*]
    CANCELLED --> [*]
    FAILED --> [*]
```

| State | Meaning | Checkpoint Persisted? | Frontend Behavior |
|---|---|---|---|
| `QUEUED` | Accepted by `apps/api`, DB row created, awaiting worker slot | No | Show queued spinner, open SSE stream |
| `RUNNING` | Active node execution in `services/ai-engine` | Yes (every super-step) | Live step graph, node latencies, streamed tokens/sentences |
| `WAITING_HITL` | Paused inside `interrupt()`; worker slot released immediately | Yes (durable) | Render approval card with preview payload & countdown |
| `VERIFYING` | Checking draft claims/citations against adjudicated evidence | Yes | Show "Verifying citations..." indicator |
| `COMPLETED` | Final response, citations, eval score, and usage persisted | Yes | Render final answer + clickable citation chips + trace |
| `CANCELLED` | Stopped by user, HITL rejection, or approval timeout | Yes | Show stopped state with partial trace |
| `FAILED` | Unrecoverable error (safe message, correlation ID) | Yes (last good state) | Show error banner + retry action |

---

## 4. Supervisor Orchestration & Dynamic Agent Execution

### 4.1 Hybrid Routing Strategy
1. **Tier 1 — Deterministic Fast Gate** (`deterministic_router_node`):
   - Explicit user override (`agent_id` / `workflow_id` pinned, or `local:` prefix).
   - Follow-up detection with conversation history → `query_rewriter_node`.
   - Greetings / simple conversational queries → `direct_chat`.
   - Pure arithmetic → `math_agent` (no LLM supervisor overhead).
   - Clear single-source doc or relation query → `rag_agent` / `knowledge_graph_agent`.
2. **Tier 2 — Dynamic Supervisor Planner** (`supervisor_planner_node`):
   - Activated for complex, multi-tool, cross-domain, or low-signal queries.
   - Reads the workspace's active **Agent Catalog** (name, description, capabilities, allowed tools, risk level).
   - Emits a structured JSON plan (`plan[]`) with explicit `depends_on` edges using LLM structured output.
   - Dispatches ready independent tasks in parallel via LangGraph `Send()` (capped by `max_parallel_workers=4`).
   - On each return at `result_aggregator_node`, inspects artifacts + non-fatal errors and decides:
     - **Advance** (dispatch next DAG layer)
     - **Re-plan** (e.g., RAG came back sparse → add `web_search_agent` if allowed, subject to HITL)
     - **Finalize** (proceed to `evidence_adjudication_node`)
     - **Abort / Escalate** (`max_supervisor_iterations` or `max_tokens` reached)

### 4.2 Dynamic Agent Compilation (`dynamic_agent_runner`)
When a task targets a user-defined agent (`agent_version_id`):
1. Load immutable snapshot from `app.agent_versions` (cached for the run lifetime).
2. Validate workspace ownership and status (`active`).
3. Enforce tool allowlist intersection: `effective_tools = agent_spec.tools ∩ workspace_policy.allowed_tools`.
4. Instantiate a bounded LangGraph subgraph (`ReAct` or single-shot structured worker) with:
   - Its own system prompt (wrapped with platform safety/untrusted-evidence framing).
   - Its resolved LLM alias from the Multi-Provider LLM Gateway.
   - Its scoped RAG collection filter (`tenant_id` + configured `document_ids` / `scope`).
   - Its own sub-step limit (`max_agent_steps`, default 4).
5. Return typed `WorkerArtifact` (text, structured JSON, citations, token usage, latency, errors) — never raw uncontrolled mutations to global state.

---

## 5. Human-in-the-Loop (HITL) Approval & Resumption Sequence

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Web as React SPA
    participant API as Control Plane (apps/api)
    participant Redis as Redis Pub/Sub
    participant Engine as AI Engine (LangGraph)
    participant PG as PostgreSQL (app + langgraph)

    User->>Web: Submit prompt ("Compare latest AI regulations with our policy PDF")
    Web->>API: POST /v1/runs
    API->>PG: INSERT app.execution_runs (QUEUED)
    API->>Engine: POST /internal/v1/runs (signed service JWT)
    API-->>Web: 202 Accepted {run_id, stream_url}
    Web->>API: GET /v1/runs/{run_id}/events (SSE)
    API->>Redis: SUBSCRIBE run_events:{run_id}

    Engine->>PG: Checkpoint safety, plan, rag_agent results
    Engine->>Engine: hitl_gate_node calls interrupt(payload)
    Engine->>PG: Save LangGraph checkpoint (interrupt)
    Engine->>Redis: PUBLISH run_events:{run_id} (hitl.required)
    Engine->>API: Internal status callback WAITING_HITL
    API->>PG: INSERT app.hitl_requests (PENDING) & UPDATE run=WAITING_HITL
    Redis-->>API: hitl.required event
    API-->>Web: SSE event: hitl.required {hitl_id, preview_payload}

    Note over Engine: Worker slot released. Pause survives restarts.

    User->>Web: Reviews preview & clicks Approve
    Web->>API: POST /v1/hitl/{hitl_id}/decision {action: "approve"}
    API->>PG: Verify owner/RBAC & UPDATE hitl_requests (APPROVED)
    API->>PG: UPDATE execution_runs (RUNNING)
    API->>Engine: POST /internal/v1/runs/{run_id}/resume (Command payload)
    Engine->>PG: Load checkpoint for (thread_id)
    Engine->>Engine: Resume from interrupt() -> worker_dispatcher_node -> web_search_agent
    Engine->>Redis: PUBLISH step/token/verified/citation/run.completed events
    Redis-->>API: Forward events
    API-->>Web: SSE stream resumes transparently
    Engine->>PG: Save final checkpoint & trace summary
    API->>PG: UPDATE execution_runs (COMPLETED, metrics, cost)
```

**Approval Trigger Policies:**
- Web search execution (when `workspace.web_hitl_enabled = true`, default `true`).
- Any MCP tool registered with `risk_level` in `("high", "critical")` or `requires_approval = true`.
- Unresolved high-impact evidence contradiction when adjudication policy is set to `escalate`.
- Explicit workflow graph approval step node.

---

## 6. Hybrid RAG + Knowledge Graph Retrieval Flow

```mermaid
flowchart LR
    Q["Query (+ active rewrite)"] --> SCOP["Scope Filter\n(tenant_id + shared + user_id uploads)"]
    SCOP --> CACHE{"Redis Cache\nrag:{hash}"}
    CACHE -->|hit| MERGE["Slot Balancer & Evidence Builder"]
    CACHE -->|miss| PAR["Parallel Retrieval"]
    PAR --> VEC["pgvector Cosine Search\n(top_k=12)"]
    PAR --> FTS["PostgreSQL FTS / BM25\n(tsvector top_k=12)"]
    PAR --> KGR["Knowledge Graph Query\n(PG kg_entities/kg_edges + NetworkX shortest path)"]
    VEC --> RRF["Reciprocal Rank Fusion (k=60)"]
    FTS --> RRF
    RRF --> RERANK["Optional Reranker\n(cross-encoder / LLM alias, off by default)"]
    RERANK --> MERGE
    KGR --> MERGE
    MERGE --> ADJ["Evidence Adjudication\n(injection quarantine, dedupe, conflicts)"]
    ADJ --> CACHE_SET["Write Redis Cache (TTL 600s)"]
    CACHE_SET --> OUT["Typed EvidenceItem[] + Provenance"]
```

- **Slot Balancing:** When private user uploads exist alongside shared workspace documents, retrieval reserves minimum slots for each (e.g., ≥2 shared + ≥2 uploaded within top 6) so neither source crowds out the other.
- **Ingestion Pipeline (Async Worker):** Parse → sanitize → chunk (sentence/paragraph aware, 1000 chars / 150 overlap) → embed → upsert `app.document_chunks` (vector + `tsvector`) → extract entities & relationship triples (hybrid LLM structured output + regex fallback) → upsert `app.kg_entities` / `app.kg_edges` with source chunk provenance → invalidate Redis `rag:{tenant_id}:*` & `kg:{tenant_id}:*`.

---

## 7. Real-Time Frontend Event Protocol (SSE)

Every event published to Redis `run_events:{run_id}` carries a monotonic `seq` ID mapped to the SSE `id:` field for automatic replay:

| SSE Event Type | When Emitted | Key Payload Fields |
|---|---|---|
| `run.status` | Lifecycle transitions (`QUEUED`, `RUNNING`, `WAITING_HITL`, `VERIFYING`, `COMPLETED`, `CANCELLED`, `FAILED`) | `run_id`, `status`, `timestamp` |
| `node.started` | Any LangGraph node begins | `step`, `node`, `agent_ref`, `label` |
| `node.completed` | Node finishes | `step`, `node`, `agent_ref`, `latency_ms`, `tokens`, `status` |
| `supervisor.plan` | Supervisor creates or revises DAG | `iteration`, `tasks[]`, `rationale` |
| `hitl.required` | Execution paused at `interrupt()` | `hitl_id`, `kind`, `risk_level`, `summary`, `preview_payload`, `expires_at` |
| `answer.token` | Unverified streaming token (only when grounding verification is off) | `delta` |
| `answer.verified` | Complete sentence cleared by grounding check (when grounding is on) | `text`, `supported_citation_ids[]` |
| `citation.added` | Verified citation attached to final answer | `citation` object |
| `grounding.report` | Grounding verifier completes | `action`, `confidence`, `supported`, `unsupported`, `contradicted` |
| `run.completed` | Final evaluation & memory write complete | `final_response`, `citations[]`, `evaluation_score`, `usage`, `cost_usd` |
| `run.error` | Recoverable warning or fatal failure | `code`, `message`, `recoverable`, `correlation_id` |
| `heartbeat` | Every 15s while idle | `ts` |

---

## 8. Error-Handling Strategy

| Failure Class | Detection | Containment & Recovery | User-Facing Behavior |
|---|---|---|---|
| **Safety guard outage / timeout** | Provider error or >10s timeout | Try configured fallback guard model once; if still failing and `SAFETY_FAIL_CLOSED=true`, block execution before any tool/RAG runs. | Safe refusal: unable to verify request safety right now; retry shortly. |
| **Primary LLM 429 / 5xx** | Gateway catches transient HTTP/timeout errors | Retry up to 2x with jittered backoff, then failover to next model in alias chain. | Seamless continuation (recorded in step trace `fallback_used=true`). |
| **MCP tool timeout / crash** | Per-call deadline (20s) or non-zero exit | Do NOT blindly retry side-effecting tools; record structured error in `state.errors`, isolate crashed stdio sidecar and respawn lazily on next call. | Supervisor degrades gracefully (answers without tool or explains limitation). |
| **RAG / KG DB transient failure** | DB connection/query error | Retry once; if unavailable, return empty evidence marked `retrieval_failed` so grounding abstains rather than fabricating facts. | Abstention with clear source unavailability notice. |
| **Redis outage** | `1.5s` connect timeout | Unified Redis client opens circuit breaker for 30s (auto-probes recovery); cache falls back to bounded in-memory dict; SSE degrades to direct PostgreSQL poll/stream; rate limiter falls back conservatively. | Slight latency increase; core execution stays healthy. |
| **Grounding verifier failure** | Exception or malformed report | Fail closed (`GROUNDING_FAIL_CLOSED=true`) → transition to `grounding_repair_node` with `abstain`. | Safe abstention advising retry or direct document inspection. |
| **Worker crash mid-run** | Heartbeat/lease expiry on `execution_runs` | Reconciliation job marks orphaned `RUNNING` run as `FAILED` (or resumable from last Postgres checkpoint via explicit retry). | Clear error card with **Resume from last checkpoint** option. |
| **Run budget exceeded** | `step_count >= max_steps` or `tokens_used >= max_tokens` | Supervisor forced directly to `evidence_adjudication_node` / partial synthesis. | Best-effort partial cited answer tagged `budget_limit_reached`. |
| **Duplicate resume / race** | Concurrent `POST /hitl/{id}/decision` | Optimistic row lock (`WHERE status = 'PENDING' RETURNING *`) in PostgreSQL ensures exactly-once resumption. | Second caller receives `409 Conflict`. |
