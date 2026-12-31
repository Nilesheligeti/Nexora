FROM python:3.12-slim AS builder

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

ARG INSTALL_CHROMA=true

COPY packages/common /app/packages/common
COPY services/ai-engine /app/services/ai-engine

RUN pip install --no-cache-dir --upgrade pip \
    && if [ "$INSTALL_CHROMA" = "true" ]; then \
         pip install --no-cache-dir --prefix=/install /app/packages/common "/app/services/ai-engine[chroma]"; \
       else \
         pip install --no-cache-dir --prefix=/install /app/packages/common /app/services/ai-engine; \
       fi

FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    LOG_JSON=true \
    PORT=8001 \
    RAG_PERSIST_DIR=/data/rag_store \
    CHECKPOINT_SQLITE_PATH=/data/checkpoints/checkpoints.db

COPY --from=builder /install /usr/local
COPY services/ai-engine /app/services/ai-engine

RUN addgroup --system --gid 10001 app \
    && adduser --system --ingroup app --uid 10001 app \
    && mkdir -p /data/rag_store /data/checkpoints /data/approvals /data/sandbox \
    && chown -R app:app /app /data

USER app
WORKDIR /app/services/ai-engine
EXPOSE 8001

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
  CMD python -c "import os, urllib.request; port = os.getenv('PORT', '8001'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3)"

CMD ["sh", "-c", "exec uvicorn app.main:app --host ${AI_ENGINE_HOST:-0.0.0.0} --port ${PORT:-${AI_ENGINE_PORT:-8001}} --workers ${UVICORN_WORKERS:-1} --proxy-headers --no-access-log"]
