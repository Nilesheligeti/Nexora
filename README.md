# AgentForge

An independent, production-structured **Multi-Agent Orchestration Platform** combining a **FastAPI Control Plane**, an internal **LangGraph AI Execution Engine**, a **React 19 + TypeScript + React Flow** frontend, **PostgreSQL 16 + pgvector**, **Redis 7**, **ChromaDB hybrid RAG**, **NetworkX Knowledge Graph**, and **MCP + Human-in-the-Loop (HITL)** execution.

---

## Architecture Diagram

```mermaid
flowchart LR
    U[Browser / Client] -->|HTTPS / WSS| WEB[apps/web<br/>React 19 + Vite + Nginx]
    WEB -->|/api/* HTTP + WS + SSE| API[apps/api<br/>FastAPI Control Plane]
    API -->|Signed Internal JWT| ENG[services/ai-engine<br/>FastAPI + LangGraph Runtime]
    API -->|SQLAlchemy Async / Alembic| PG[(PostgreSQL 16 + pgvector<br/>app schema)]
    API -->|Optional Cache / Circuit Breaker| REDIS[(Redis 7 AOF)]
    ENG -->|LangGraph Checkpoints| PG
    ENG -->|Hybrid RAG + Embeddings| CHROMA[(ChromaDB + BM25 + RRF)]
    ENG -->|Entities & Multi-Hop Paths| KG[(NetworkX Knowledge Graph)]
    ENG -->|UnifiedLLMGateway| LLM[Ollama / Groq / Gemini / DeepSeek / OpenAI]
    ENG -->|JSON-RPC 2.0 Streamable HTTP| MCP[MCP Tool Servers]
```

---

## Features

- **Multi-Agent Orchestration (LangGraph `StateGraph`)**: Dynamic Supervisor routing supporting sequential, parallel (`Send()`), conditional, hierarchical (`hierarchical_lead`), dynamic delegation, retries, timeouts, cancellation, checkpointing, and failure recovery.
- **12 Specialized Agents**: Safety, Intent Classification, Clarification, Query Rewriting, Recency Guard, Human Approval, Web Research, Knowledge Graph, RAG, Mathematics, Response Generation, and Evaluation — plus dynamic registration.
- **Unified 5-Provider LLM Layer**: Seamless switching across **Ollama** (local auto-discovery), **Groq**, **Google Gemini**, **DeepSeek**, and **OpenAI**, with encrypted BYOK API keys (`AES-256-GCM`), credential validation, rate-limit backoff, and streaming support.
- **Document Intelligence & Retrieval**: PDF, DOCX, TXT, and Markdown uploads with magic-byte validation, chunking, ChromaDB vector search, BM25 lexical search, Reciprocal Rank Fusion (RRF), reranking, prompt-injection quarantine, source citations, and workspace/user isolation.
- **Knowledge Graph**: Persistent NetworkX graph with entity/relationship extraction, search, traversal, multi-hop shortest path, and visualization JSON export.
- **MCP Tools & Human-in-the-Loop**: Streamable HTTP MCP client, built-in tools (`calculator`, `web_search`, `document_search`, sandboxed `file_ops`), permission & approval verification, native LangGraph `interrupt()` + `Command(resume=...)`, and TTL approval inbox.
- **Enterprise Control Plane & Security**: Argon2id password hashing, HS256 JWT auth, workspace RBAC (`viewer < builder < admin < owner`), SSRF outbound URL guard, upload size/type guards, HTTP security headers, RFC 9457 errors, and live WebSocket + SSE execution streaming.
- **React Engineering Dashboard (14 Pages)**: Dashboard, AI Chat, Agent Studio, Agent Marketplace, Workflow Builder (React Flow), Execution Center, Knowledge Base, Knowledge Graph, MCP Tools, Model Management, Approvals, Execution History, Monitoring, and Settings.

---

## Technology Stack

| Layer | Technologies |
|---|---|
| **Frontend** | React 19, TypeScript 5.7, Vite 6, `@xyflow/react` (React Flow), `lucide-react`, Nginx |
| **Control Plane API** | Python 3.11+, FastAPI, Uvicorn, SQLAlchemy 2.0 (Async), Alembic, Argon2id, PyJWT, `cryptography` (AES-256-GCM) |
| **AI Execution Engine** | Python 3.11+, FastAPI, LangChain Core, LangGraph, ChromaDB, NetworkX, `pypdf`, `python-docx`, `httpx` |
| **Persistence & Cache** | PostgreSQL 16 + `pgvector` (SQLite dev/test supported), Redis 7 (AOF persistence, optional fallback) |
| **Shared Common** | `packages/common` (structured JSON logging with redaction, internal JWTs, SSRF URL safety, RFC 9457 errors, resilient Redis client) |
| **CI/CD & Containers** | Docker (multi-stage, non-root), Docker Compose (`prod` override), GitHub Actions (isolated virtualenvs, PG16/Redis7, GHCR) |

---

## Repository Structure

| Path | Responsibility |
|---|---|
| `apps/web/` | React 19 + TypeScript + Vite SPA + unprivileged Nginx config with WebSocket proxy |
| `apps/api/` | FastAPI Control Plane API, Alembic migrations, auth/RBAC, REST + WebSocket/SSE routes |
| `services/ai-engine/` | Internal-only FastAPI + LangGraph runtime, 12 specialized agents, RAG/KG, MCP, HITL |
| `packages/common/` | Shared logging, internal JWT auth, URL/SSRF safety, error formatting, Redis client |
| `.github/workflows/` | GitHub Actions CI/CD pipeline (`ci-cd.yml`) |
| `scripts/` | Local dev & verification scripts (`dev.ps1`, `dev.sh`, `check.ps1`) |
| `docs/` | Architecture docs, test report, security audit, performance report, deployment guide |

---

## Installation

### Prerequisites
- **Python 3.11+** (tested on Python 3.14.2 locally; Docker images target Python 3.12)
- **Node.js 22.12+** (required to install/build/run `apps/web`)
- **Docker & Docker Compose** (recommended for full PostgreSQL 16 + pgvector + Redis 7 stack)
- Optional: **Ollama** (`http://127.0.0.1:11434`) for local LLM inference

### Environment Setup

```powershell
# Copy the template (NEVER commit .env)
Copy-Item .env.example .env

# Generate 3 strong random secrets (>= 32 chars each)
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Populate `JWT_SECRET`, `INTERNAL_SERVICE_SECRET`, `FIELD_ENCRYPTION_KEY`, and (for production) `POSTGRES_PASSWORD` and `CORS_ORIGINS` in `.env`. See [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md) for the full variable reference.

---

## Local Execution

### Backend Services (Windows PowerShell)
```powershell
# Run migrations (SQLite dev mode example)
$env:DATABASE_URL="sqlite+aiosqlite:///./data/agentforge_dev.db"
Push-Location apps/api; python -m alembic upgrade head; Pop-Location

# Start Control Plane (:8000) & AI Engine (:8001)
.\scripts\dev.ps1
```

### Frontend (`apps/web`)
```bash
cd apps/web
npm install
npm run dev   # http://127.0.0.1:5173 (proxies /api HTTP + WS to :8000)
```

### Verification Suite
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\check.ps1
```
Latest verified run: **52 / 52 Python tests passed** (`common: 4`, `api: 11`, `ai-engine: 37`). See [docs/TEST_REPORT.md](docs/TEST_REPORT.md).

---

## Docker Execution

### Development / Full Local Stack
```bash
cp .env.example .env   # set JWT_SECRET, INTERNAL_SERVICE_SECRET, FIELD_ENCRYPTION_KEY
docker compose up -d --build
```
- Web UI: `http://127.0.0.1:8080`
- Control Plane API: `http://127.0.0.1:8000`
- Health / Readiness: `http://127.0.0.1:8080/api/readyz`

### Production Compose Override
Enforces required secrets (`:?`), hides `postgres`/`redis`/`api` ports behind `web`, enables JSON logging, and sets `APP_ENV=production`:
```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

For free and low-cost managed hosting instructions (Cloudflare Pages, Vercel, Neon/Supabase Postgres, Upstash Redis, Render, Railway, Fly.io), see [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md).

---

## API Documentation

When `apps/api` is running:
- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **ReDoc:** `http://127.0.0.1:8000/redoc`
- **OpenAPI JSON:** `http://127.0.0.1:8000/openapi.json`
- **AI Engine internal docs (private network only):** `http://127.0.0.1:8001/docs`

Written contracts: [docs/architecture/API_CONTRACTS.md](docs/architecture/API_CONTRACTS.md).

---

## Screenshots

> *UI screenshots have not been captured yet.* `node`/`npm` are not installed in the current build workstation, so the React frontend (`apps/web`) has been verified statically (20 TS/TSX files, 0 missing relative imports) rather than rendered in a browser. Screenshots should be added here after running `npm install && npm run build` or `docker compose up --build`.

---

## Limitations

- **Live cloud deployment not yet verified:** All Dockerfiles, Compose overrides, CI/CD workflows, and hosting guides are prepared, but no live cloud environment has been deployed or smoke-tested yet.
- **Local workstation gaps:** `node`/`npm`, `docker`, PostgreSQL 16 server, Redis 7 server, and cloud LLM API keys (`groq`, `gemini`, `deepseek`, `openai`) were unavailable locally during review. `vite build`, live Postgres/Redis, and cloud LLM calls are verified by config/CI/mocks rather than live execution here.
- **Known open engineering items** (see [docs/SECURITY_AUDIT.md](docs/SECURITY_AUDIT.md) and [docs/PERFORMANCE_REPORT.md](docs/PERFORMANCE_REPORT.md)): JWT currently stored in `localStorage` (recommended migration to `HttpOnly` cookies), no built-in HTTP rate limiting yet, literal-only SSRF check (no DNS-rebinding pin), 250ms DB polling for WebSocket tailing, and uncached `/monitoring/summary` health probe when AI Engine is offline.

---

## Documentation Index

- [Test Report](docs/TEST_REPORT.md)
- [Security Audit](docs/SECURITY_AUDIT.md)
- [Performance Report](docs/PERFORMANCE_REPORT.md)
- [Deployment Guide](docs/DEPLOYMENT_GUIDE.md)
- [Development Setup](docs/DEVELOPMENT_SETUP.md)
- [System Architecture](docs/architecture/SYSTEM_ARCHITECTURE.md)
- [Agent Execution Flow](docs/architecture/AGENT_EXECUTION_FLOW.md)
- [Database Schema](docs/architecture/DATABASE_SCHEMA.md)
- [API Contracts](docs/architecture/API_CONTRACTS.md)
- [Security Design](docs/architecture/SECURITY_DESIGN.md)
- [Reference Analysis](docs/REFERENCE_ANALYSIS.md)

## Attribution

Multi-agent orchestration concepts were independently studied from [`Theepankumargandhi/Multi-Agent-Orchestration`](https://github.com/Theepankumargandhi/Multi-Agent-Orchestration) (MIT License, Copyright © 2025 Theepan Kumar Gandhi). No code was copied verbatim.
