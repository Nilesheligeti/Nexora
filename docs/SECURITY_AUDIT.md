# AgentForge Security Audit

**Date:** 2026-12-31  
**Scope:** Control Plane API (`apps/api`), AI Execution Engine (`services/ai-engine`), Shared Package (`packages/common`), Frontend (`apps/web/src`).  
**Verification:** Automated regression tests in [test_security_audit.py](file:///c:/Users/91888/Desktop/AgentFordge(1)/apps/api/tests/test_security_audit.py) and [test_security_and_concurrency.py](file:///c:/Users/91888/Desktop/AgentFordge(1)/services/ai-engine/tests/test_security_and_concurrency.py).

---

## Summary of Controls Audited

| Domain | Status | Evidence |
|---|---|---|
| Authentication (Argon2id + HS256 JWT + Internal Service JWT) | PASS (with note) | `security.py`, `internal_auth.py`; `401` enforced on missing/invalid/expired tokens; WS pre-accept rejected (`403`) |
| Authorization & RBAC (`viewer < builder < admin < owner`) | **FIXED & PASS** | Privilege escalation (`admin` → `owner`) blocked with `403` |
| Workspace Isolation (tenant boundary) | **FIXED & PASS** | All repositories require `workspace_id`; cross-workspace `llm_configuration_id` IDOR fixed (`404`) |
| API Key Protection (BYOK) | PASS | AES-256-GCM encryption at rest (`nonce + ciphertext`), `has_api_key` boolean only in responses, Gemini key sent via `x-goog-api-key` header |
| Input Validation & SSRF Protection | **FIXED & PASS** | Added [url_safety.py](file:///c:/Users/91888/Desktop/AgentFordge(1)/packages/common/agentforge_common/url_safety.py); blocks metadata IPs, link-local/multicast/unspecified, non-HTTP(S) schemes, and loopback for cloud providers |
| File Upload Validation | **FIXED & PASS** | Control Plane + AI Engine enforce extension allowlist, non-empty check, `max_upload_bytes` (`413`), basename traversal stripping, and PDF (`%PDF-`) / DOCX (`PK\x03\x04`) magic-byte checks |
| Tool Permission & HITL Approval Validation | **FIXED & PASS** | Client-supplied `approved: true` is no longer trusted on public tool execution; requires verified, unexpired `APPROVED` `ApprovalRequest` in DB |
| HTTP Security Headers & CORS | **FIXED & PASS** | Added `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on `/v1/*`; tightened CORS methods/headers |
| Prompt Injection / Safety Guardrail | PASS | `SafetyAgent` blocks injection/exfiltration/malware patterns deterministically and fails closed on errors; soft LLM timeout (`3.5s`) prevents false blocks during slow local Ollama cold starts |

---

## Issues Found & Fixed During This Review

| ID | Severity | Location | Finding | Fix Applied |
|---|---|---|---|---|
| SEC-01 | **High** | `apps/api/app/routers/platform_proxy.py` (`execute_tool_route`) | Public HTTP body accepted raw `"approved": true`, allowing any `builder` to bypass human approval gates on `high`/`critical` tools (`file_ops`, `web_search`). | Replaced trust in raw `approved` boolean with DB verification of `approval_id` (`workspace_id` match, `status == "APPROVED"`, unexpired). Tested for `404`/`409`/`410`. |
| SEC-02 | **High** | `apps/api/app/routers/platform_proxy.py` & `services/ai-engine/app/main.py` (`upload_document`) | Unbounded `await file.read()` allowed large-file memory DoS; filename was not sanitized before building `storage_key`; no early extension/empty check on Control Plane. | Bounded reads to `max_upload_bytes + 1` (HTTP `413`), validated extension allowlist and non-empty body, and stripped paths via `Path(...).name`. |
| SEC-03 | **High** | `apps/api/app/routers/models_mgmt.py` & `services/ai-engine/app/mcp/client.py` | Caller-supplied `base_url` / MCP endpoint URLs lacked scheme and cloud-metadata/SSRF validation (`169.254.169.254`, `file://`, loopback cloud URLs). | Added shared `validate_outbound_url()` in `agentforge_common.url_safety`; enforced on provider save/discover/test and MCP server registration/RPC calls. |
| SEC-04 | **Medium** | `apps/api/app/routers/auth.py` (`assign_member`) | An `admin` could assign the `owner` role (privilege escalation). | Restricted assigning `role == "owner"` to callers whose current workspace role is `owner` (`403`). |
| SEC-05 | **Medium** | `apps/api/app/routers/agents.py` | `create_agent`, `update_agent`, and `publish_agent_version` did not verify `llm_configuration_id` belonged to the caller's workspace; `get_agent` fetched `AgentVersion` by ID without `workspace_id` filter. | Added `_validate_llm_config_in_workspace()` and scoped `AgentVersion` lookup by `workspace_id`. |
| SEC-06 | **Medium** | `services/ai-engine/app/retrieval/extractor.py` | `.pdf` and `.docx` uploads were passed directly to `pypdf`/`python-docx` without verifying file signature magic bytes. | Added `%PDF-` signature check for PDF and ZIP/OOXML (`PK\x03\x04` / `PK\x05\x06`) check for DOCX. |
| SEC-07 | **Medium** | `apps/api/app/main.py` | Missing standard defensive HTTP response headers and overly permissive CORS (`allow_methods=["*"]`, `allow_headers=["*"]`). | Added `nosniff`, `DENY`, `no-referrer`, `no-store` (for `/v1/*`), and explicit CORS method/header allowlists. |

---

## Unresolved / Open Security Items (Honest Report)

| ID | Severity | Area | Description & Recommended Remediation |
|---|---|---|---|
| OPEN-01 | **Medium** | `apps/web/src/App.tsx` | Access JWT is stored in `localStorage` (`agentforge_access_token`). Any future XSS vulnerability could exfiltrate it. **Recommendation:** migrate to `HttpOnly; Secure; SameSite=Lax` session cookies with CSRF protection (and add short-lived access + rotating refresh tokens). |
| OPEN-02 | **Medium** | `apps/api/app/routers/executions.py` (`execution_websocket`) | WebSocket accepts JWT via `?token=` query parameter (browser WebSocket API limitation). Query params can appear in reverse-proxy access logs. **Recommendation:** mask `token` in proxy logs or use a short-lived one-time WS ticket issued over `POST`. |
| OPEN-03 | **Medium** | API-wide | No HTTP rate limiting / brute-force lockout is implemented on `/v1/auth/login`, `/v1/auth/register`, or execution dispatch endpoints. **Recommendation:** add Redis-backed sliding-window rate limits per IP and per user/workspace before internet exposure. |
| OPEN-04 | **Medium** | `packages/common/agentforge_common/url_safety.py` | SSRF validator inspects literal IP/hostname strings without DNS resolution (DNS rebinding or hostname resolving to `169.254.169.254` / RFC 1918 is not blocked at socket connect time). **Recommendation:** enforce egress firewall rules or resolve DNS + pin validated IP in production. |
| OPEN-05 | **Low** | `services/ai-engine/app/main.py` | `max_bytes` in `/internal/v1/documents/upload` is hardcoded to `10_485_760` (10 MiB) instead of reading `EngineSettings.max_upload_bytes`. **Recommendation:** expose `max_upload_bytes` on `EngineSettings`. |
| OPEN-06 | **Low** | `apps/api/app/config.py` | When `APP_ENV != production` and `FIELD_ENCRYPTION_KEY` is unset, `models_mgmt.py` falls back to `jwt_secret` for AES-256-GCM key derivation. Production startup strictly fails fast if any secret is `< 32` chars. **Recommendation:** keep dedicated keys distinct in staging as well. |
| OPEN-07 | **Info** | `apps/api/app/routers/platform_proxy.py` | No malware/AV scanning on uploaded documents and no dependency CVE scan (`pip-audit`/`npm audit`) was run in this offline environment. |
