# Security Design — AgentForge

> **Baseline:** Greenfield defense-in-depth security architecture addressing multi-tenancy, dynamic agents, LLM prompt injection, MCP tool execution, HITL integrity, and secret protection.

---

## 1. Authentication & Authorization Flow

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Web as React SPA
    participant API as Control Plane (apps/api)
    participant Redis as Redis (JTI + Rate Limit)
    participant PG as PostgreSQL (RLS)
    participant Engine as AI Engine (internal)

    User->>Web: Login (email + password)
    Web->>API: POST /v1/auth/login
    API->>PG: Fetch user + Argon2id hash
    API->>API: Verify password (constant-time)
    API->>API: Sign Access JWT (15m, jti, sub, ws_roles) + Refresh Token (7d)
    API-->>Web: 200 {access_token} + Set-Cookie: af_refresh (HttpOnly, Secure, SameSite=Lax)

    User->>Web: API Request / Run
    Web->>API: Authorization: Bearer <access_jwt>
    API->>API: Validate signature, exp, aud
    API->>Redis: Check jti not in revocation list + rate limit
    API->>PG: Verify workspace_id membership & RBAC role
    API->>PG: SET LOCAL app.current_workspace_id / app.current_user_id

    API->>Engine: Mint Internal Service JWT (60s TTL, aud=ai-engine, scopes, run_id, tenant_id, user_id)
    Engine->>Engine: Verify internal JWT signature & audience
    Engine->>PG: Query strictly scoped to tenant_id + user_id via RLS
```

### RBAC Matrix
| Capability | `viewer` | `builder` | `admin` | `owner` |
|---|:---:|:---:|:---:|:---:|
| Run chat / agents & view own runs | Yes | Yes | Yes | Yes |
| Manage own HITL approvals & memories | Yes | Yes | Yes | Yes |
| Create/version agents & workflows | No | Yes | Yes | Yes |
| Upload documents (private or workspace) | No | Yes | Yes | Yes |
| Delete any workspace doc / manage MCP servers | No | No | Yes | Yes |
| Manage BYOK provider keys & view audit logs | No | No | Yes | Yes |
| Delete workspace / manage owners | No | No | No | Yes |

---

## 2. Threat Model & Mitigations

| Threat | Attack Surface | Mitigation |
|---|---|---|
| **Cross-tenant data leakage** | Shared PG tables, RAG vector search, KG traversal, Redis cache, checkpoints | Mandatory `workspace_id` + `visibility`/`owner_user_id` filters in every query **plus** PostgreSQL RLS; Redis keys always prefixed with `workspace_id` (and `user_id` for private uploads); LangGraph `thread_id` verified against `app.threads` owner before resume. |
| **Indirect prompt injection** | Uploaded PDFs, web search snippets, MCP tool outputs, recalled memories | All retrieved text wrapped in `<untrusted_evidence>` delimiters with explicit system instruction never to execute commands from data; `evidence_adjudication_node` runs injection pattern quarantine before synthesis; `memory_write_node` rejects poisoning patterns and PII. |
| **Unauthorized tool execution / SSRF** | Dynamic agents & user-registered MCP servers | Strict tool allowlist intersection (`agent_spec ∩ workspace_policy`); `streamable_http` MCP URLs checked against egress allowlist blocking RFC1918/loopback/cloud-metadata (`169.254.169.254`); `stdio` MCP servers restricted to admin-registered binaries running inside unprivileged containers with stripped env. |
| **HITL spoofing / bypass** | Chat messages containing fake `"APPROVE"` text, replay, concurrent requests | Chat text is **never** parsed as an approval decision. Approval requires an authenticated `POST /v1/hitl/{id}/decision` bound to an active LangGraph `interrupt()` checkpoint, with atomic `WHERE status='PENDING'` lock and audit log entry. |
| **Hallucinated / fabricated citations** | LLM inventing URLs, pages, or contradicting evidence | `grounding_verifier_node` validates claim alignment and citation membership strictly against retrieved `EvidenceItem[]`; fails closed (`abstain` or strip unsupported claims). |
| **Secret leakage** | Provider API keys, MCP tokens, internal JWT secrets | Envelope encryption (AES-256-GCM) with rotatable `key_version` in DB; keys decrypted only in `services/ai-engine` memory for the duration of the outbound call; `/v1/capabilities` and `/providers` never return raw secrets; redaction filter on structured logs and LangSmith traces. |
| **Denial of Service / runaway agent loops** | Recursive supervisor delegation, massive PDFs, prompt flooding | Hard caps: `max_steps=12`, `max_supervisor_iterations=5`, `max_parallel_workers=4`, per-run token/cost budget, upload size cap (10 MB default), `max_chunks=1500`, Redis sliding-window rate limits, SSE connection caps per user. |
| **Unsafe / harmful user prompts** | Jailbreaks, prohibited content | Entry-point `safety_node` screens every request **before** any RAG/KG/web/MCP call; **fail-closed** by default (`SAFETY_FAIL_CLOSED=true`). |
| **Database privilege escalation** | Compromised AI Engine attempting to alter users/RBAC | Separate DB roles: `ai_engine_db_user` cannot modify `app.users`, `app.workspace_members`, `app.audit_logs`, or `app.provider_configs`. `api_db_user` cannot tamper with `langgraph.*` checkpoints. |

---

## 3. Transport, Container & Supply-Chain Hardening

- **Edge Security:** TLS 1.2+ mandatory outside localhost; strict CORS origin allowlist; `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `frame-ancestors 'none'`.
- **Internal Service Isolation:** `services/ai-engine`, PostgreSQL, and Redis reside on a private internal network with no public ingress; optional mTLS in production Kubernetes deployments.
- **Container Hardening:** Non-root UID (`10001`), `read_only: true` root filesystem where supported (writable `/tmp` tmpfs with `noexec,nosuid`), `cap_drop: ALL`, `security_opt: no-new-privileges:true`.
- **CI Security Gates:** Dependency vulnerability scanning (`pip-audit` + `npm audit --omit=dev`), static linting (`ruff`, `tsc`), secret scanning, and automated **AI security evals** (zero cross-tenant leakage, zero memory poisoning ASR, zero unsafe grounding releases).

---

## 4. Auditability & Data Governance

- **Immutable Audit Trail (`app.audit_logs`):** Logs authentication events, role changes, provider/MCP registration, agent/workflow version publishes, HITL approvals/rejections, document deletions, and security blocks.
- **Memory Privacy Controls:** Opt-in per workspace, automatic email/phone/key redaction before persistence, HMAC integrity check on read/write, and self-service **export** (`GET /memories/export`) & **deletion** (`DELETE /memories/{id}`).
- **Right to Erasure:** Deleting a user or document cascades across `app.document_chunks`, `app.kg_edges`, object storage blobs, and invalidates cached retrieval entries.
- **Environment Variable Hygiene:** Production startup fails fast if `JWT_SECRET`, `INTERNAL_SERVICE_SECRET`, or `FIELD_ENCRYPTION_KEY` is missing, weak (`< 32` chars), or uses a development placeholder.
