# AgentForge Deployment Guide

> **Deployment Status:** Deployment manifests, Dockerfiles, CI/CD, and guides are prepared in this repository. **No live cloud deployment has been executed or verified yet**, and Docker/Node.js are not installed on the local workstation used to author these files. Always run a staging verification pass before opening production traffic.

---

## 1. Pre-Deployment Security Checklist

1. **Generate three distinct secrets** (minimum 32 random characters each; production startup fails fast if any is missing or too short):
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
   - `JWT_SECRET` (Control Plane user access tokens)
   - `INTERNAL_SERVICE_SECRET` (shared ONLY between `api` and `ai-engine` for internal HS256 JWTs)
   - `FIELD_ENCRYPTION_KEY` (AES-256-GCM encryption for stored BYOK LLM provider keys)
2. **Never commit `.env`** — `.gitignore` and `.dockerignore` exclude `.env` and `.env.*` (except `.env.example`).
3. **Set explicit HTTPS `CORS_ORIGINS`** (no `*`), e.g.:
   ```env
   CORS_ORIGINS=https://app.yourdomain.com
   ```
4. **Never expose `ai-engine` (port `8001`), `postgres` (`5432`), or `redis` (`6379`) to the public internet.** Only `web` (or a reverse proxy in front of `web`/`api`) should be publicly reachable.
5. **TLS / Reverse Proxy:** Terminate HTTPS at Caddy, Traefik, Cloudflare, or your platform load balancer so `wss://` WebSockets and `https://` SSE streams work cleanly. Set `FORWARDED_ALLOW_IPS` to the trusted proxy IP/CIDR.
6. **Persistent Volumes:** Back up `pgdata` (PostgreSQL `app` + `langgraph` schemas), `redisdata` (Redis AOF), and `ai_engine_data` (ChromaDB vectors, NetworkX graph persistence, approvals, sandbox).

---

## 2. Production Docker Compose (Single VPS / Self-Hosted)

Works on any low-cost Linux VM (e.g., Hetzner Cloud CAX11/CPX21 ~€4–8/mo, DigitalOcean Basic Droplet, Oracle Cloud Free Tier ARM VM).

```bash
# 1. Copy environment template and fill in strong secrets + domain CORS
cp .env.example .env
nano .env   # set APP_ENV=production, secrets, POSTGRES_PASSWORD, CORS_ORIGINS

# 2. Build and start with strict production override
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build

# 3. Verify health & readiness
docker compose ps
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8080/api/readyz
```

### Container Hardening & Restart Policies
- All containers run with `restart: unless-stopped`, JSON log rotation (`20m` × 5 files), and active `HEALTHCHECK` probes.
- Startup order is strictly gated by `depends_on` + `condition: service_healthy`: `postgres` & `redis` → `ai-engine` → `api` (runs `alembic upgrade head` in `entrypoint.sh`) → `web` (`nginx-unprivileged`, `read_only: true`, `cap_drop: ALL`).
- All backend images run as non-root UID `10001`.

### Database Backup & Restore
```bash
# Backup PostgreSQL
docker compose exec -T postgres pg_dump -U agentforge agentforge | gzip > backup_$(date +%F).sql.gz

# Restore PostgreSQL
gunzip -c backup_YYYY-MM-DD.sql.gz | docker compose exec -T postgres psql -U agentforge agentforge
```

---

## 3. Free & Low-Cost Managed Hosting Options

For a managed stack without maintaining a VM, split the components cleanly:

| Component | Recommended Free / Low-Cost Options | Key Notes |
|---|---|---|
| **Frontend (`apps/web`)** | **Cloudflare Pages** (Free) or **Vercel** (Free Hobby) | Root dir `apps/web`, build `npm run build`, output `dist`, set `VITE_API_BASE_URL=https://api.yourdomain.com`. Add SPA rewrite to `/index.html`. |
| **PostgreSQL 16 + pgvector** | **Neon** (Free tier, supports `pgvector`) or **Supabase** (Free tier, supports `pgvector`) | Enable `CREATE EXTENSION IF NOT EXISTS vector;`. Use `postgresql+psycopg://...` for `apps/api` and `postgresql://...` for `services/ai-engine`. |
| **Redis 7** | **Upstash Redis** (Free serverless tier, TLS `rediss://`) | Set `CACHE_USE_REDIS=true` and `REDIS_URL=rediss://...`. If omitted, set `CACHE_USE_REDIS=false`. |
| **Control Plane (`apps/api`)** | **Render** (Starter $7/mo or Free spin-down), **Railway** (~$5/mo usage), or **Fly.io** (small VM) | Build from repo root using `apps/api/Dockerfile`. Public HTTPS service. Set `AI_ENGINE_URL` to the **private network URL** of `ai-engine`. |
| **AI Engine (`services/ai-engine`)** | **Railway** (private network), **Render** (Private Service), or **Fly.io** (internal `.internal` app) | Build from repo root using `services/ai-engine/Dockerfile`. Keep **private** (no public domain). Mount a persistent disk at `/data` for ChromaDB & Graph data. Set `INSTALL_CHROMA=false` if RAM is `< 512 MB`. |
| **LLM Providers** | **Groq** (generous free tier), **Google Gemini** (free tier), **DeepSeek** (low-cost API), or self-hosted **Ollama** (on VPS/GPU box) | Configure API keys as platform secret environment variables or encrypted BYOK via Model Management UI. |

> **RAM Note for `services/ai-engine`:** Installing `chromadb` increases image size and baseline RAM. On 512 MB free-tier containers, build with `--build-arg INSTALL_CHROMA=false` (falls back cleanly to pure-Python persistent BM25 + hash retrieval) or deploy on a ≥1 GB RAM instance for full ChromaDB vector retrieval.

---

## 4. Environment Variable Reference

| Variable | Service(s) | Required in Prod | Purpose |
|---|---|---|---|
| `APP_ENV` | `api`, `ai-engine` | Yes (`production`) | Enables strict secret validation |
| `LOG_JSON` | `api`, `ai-engine` | Recommended (`true`) | Structured JSON logging with secret redaction |
| `CORS_ORIGINS` | `api` | Yes | Comma-separated explicit HTTPS frontend origins |
| `JWT_SECRET` | `api` | Yes (`>= 32` chars) | Signs user HS256 JWTs |
| `INTERNAL_SERVICE_SECRET` | `api`, `ai-engine` | Yes (`>= 32` chars) | Signs/verifies internal Control Plane ↔ AI Engine JWTs |
| `FIELD_ENCRYPTION_KEY` | `api` | Yes (`>= 32` chars) | AES-256-GCM key for BYOK provider API keys |
| `DATABASE_URL` | `api`, `ai-engine` | Yes | PostgreSQL URL (`postgresql+psycopg://...` for `api`, `postgresql://...` for `ai-engine`) |
| `REDIS_URL` | `api`, `ai-engine` | Optional | Redis 7 URL (`redis://` or `rediss://`) |
| `CACHE_USE_REDIS` | `api`, `ai-engine` | Optional | Set `false` if deploying without Redis |
| `AI_ENGINE_URL` | `api` | Yes | Private URL of `services/ai-engine` |
| `RUN_MIGRATIONS` | `api` | Optional (`true`) | Auto-runs `alembic upgrade head` on container start |
| `UVICORN_WORKERS` | `api`, `ai-engine` | Optional | Worker processes (`api` default `2`, `ai-engine` default `1`) |
| `FORWARDED_ALLOW_IPS` | `api` | Behind proxy | Trusted proxy IPs for `X-Forwarded-*` headers |
| `VITE_API_BASE_URL` | `web` (build arg) | Yes | `/api` (Nginx proxy) or `https://api.yourdomain.com` |
| `OLLAMA_BASE_URL` | `ai-engine` | Optional | Local/private Ollama URL (blank disables Ollama) |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY` | `ai-engine` | Optional | Server-side fallback keys (never returned to frontend) |
| `TAVILY_API_KEY` | `ai-engine` | Optional | Enables live web search in `web_search` tool |

---

## 5. CI/CD Pipeline (GitHub Actions)

Workflow: [`.github/workflows/ci-cd.yml`](../.github/workflows/ci-cd.yml)

1. **`backend-and-ai-tests`**: Spins up real `pgvector/pgvector:pg16` + `redis:7-alpine`, installs `api` and `ai-engine` into **isolated virtualenvs**, runs `compileall`, verifies Alembic `upgrade head → downgrade -1 → upgrade head` on PostgreSQL 16, and executes all test suites.
2. **`frontend-build`**: Runs `npm install` + `npm run build` (`tsc --noEmit && vite build`) on Node 22.
3. **`docker-build`**: Builds all 3 Docker images (`api`, `ai-engine`, `web`) with layer caching and pushes to GitHub Container Registry (`ghcr.io`) on pushes to `main` or `v*` tags.

---

## 6. Post-Deployment Smoke Verification

Once deployed to a live URL, verify every layer before declaring the deployment live:

1. `GET https://<domain>/healthz` → `200 ok`
2. `GET https://<domain>/api/readyz` → `200 {"status": "ready", ...}` (Postgres, Redis, AI Engine all `ok`)
3. Register a user, log in, upload a TXT document, run a query with citations, verify WebSocket live events (`wss://<domain>/api/v1/workspaces/<ws>/executions/<id>/ws`), and trigger + approve one HITL run.
4. Confirm logs emit structured JSON with correlation IDs and **no** API keys or plaintext JWTs.
