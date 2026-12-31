# Development Setup — AgentForge

## Prerequisites

- **Python 3.11+** (verified locally with Python 3.14)
- **Node.js 22.12+** & **npm** (required to install/build `apps/web`)
- **Docker Desktop** (recommended for PostgreSQL 16 + `pgvector` and Redis 7)

## 1. Environment Variables

Copy `.env.example` to `.env` (never overwrite an existing `.env` or commit secrets):

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Generate strong secrets for local or production use:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Populate in `.env`:
- `JWT_SECRET` — user auth token signing key (required ≥32 chars in `production`).
- `INTERNAL_SERVICE_SECRET` — shared HS256 secret used exclusively between `apps/api` and `services/ai-engine`.
- `FIELD_ENCRYPTION_KEY` — envelope encryption key for BYOK provider keys (required ≥32 chars in `production`).
- `DATABASE_URL` — optional in foundation dev; required for PostgreSQL readiness & Alembic migrations.
- `CACHE_USE_REDIS` / `REDIS_URL` — Redis caching, rate limits, Pub/Sub (falls back safely via circuit breaker when unreachable).
- Provider keys (`OPENAI_API_KEY`, `GROQ_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`) — optional at foundation stage; never exposed to the frontend.

## 2. Python Virtual Environment Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e packages/common -e "apps/api[dev]" -e "services/ai-engine[dev]"
```

Optional LangGraph runtime packages (installed in orchestration phase):

```powershell
python -m pip install -e "services/ai-engine[langgraph]"
```

## 3. Running Services Locally

### Option A: PowerShell helper (API + AI Engine)
```powershell
.\scripts\dev.ps1
```

### Option B: Separate terminals
```powershell
# Terminal 1 — AI Execution Engine (internal, port 8001)
uvicorn app.main:app --app-dir services/ai-engine --host 127.0.0.1 --port 8001 --reload

# Terminal 2 — Control Plane API (public, port 8000)
uvicorn app.main:app --app-dir apps/api --host 127.0.0.1 --port 8000 --reload

# Terminal 3 — Frontend SPA (requires Node 22.12+, port 5173)
cd apps/web
npm install
npm run dev
```

### Option C: Full stack with Docker Compose
```bash
docker compose up --build
```
- Web UI: `http://127.0.0.1:8080`
- Control Plane API: `http://127.0.0.1:8000/docs`
- AI Engine: internal network only (`http://ai-engine:8001`)

## 4. Health Checks & Verification

| Service | Endpoint | Auth | Expected |
|---|---|---|---|
| Control Plane | `GET http://127.0.0.1:8000/healthz` | None | `200 {"status": "ok"}` |
| Control Plane | `GET http://127.0.0.1:8000/readyz` | None | `200` when AI Engine (+ configured DB/Redis) healthy, `503` otherwise |
| Control Plane | `GET http://127.0.0.1:8000/v1/capabilities` | None | `200` feature flags & provider availability (no secrets) |
| AI Engine | `GET http://127.0.0.1:8001/healthz` | None | `200 {"status": "ok"}` |
| AI Engine | `GET http://127.0.0.1:8001/internal/v1/healthz` | Internal JWT | `401` without token, `200` with valid service JWT |
| AI Engine | `GET http://127.0.0.1:8001/internal/v1/capabilities` | Internal JWT | `401` without token, `200` masked provider summary |

## 5. Running Tests & Checks

```powershell
.\scripts\check.ps1
```

## 6. Database Migrations (Alembic)

When PostgreSQL is running and `DATABASE_URL` is configured:

```powershell
cd apps/api
alembic upgrade head
```

*(Foundation phase initializes the Alembic environment targeting the `app` schema; domain table migrations are added in the next implementation phase.)*
