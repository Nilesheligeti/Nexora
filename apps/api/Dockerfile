FROM python:3.12-slim AS builder

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

COPY packages/common /app/packages/common
COPY apps/api /app/apps/api

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir --prefix=/install /app/packages/common /app/apps/api

FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    LOG_JSON=true \
    PORT=8000 \
    RUN_MIGRATIONS=true

COPY --from=builder /install /usr/local
COPY apps/api /app/apps/api
COPY apps/api/entrypoint.sh /app/entrypoint.sh

RUN sed -i 's/\r$//' /app/entrypoint.sh \
    && chmod +x /app/entrypoint.sh \
    && addgroup --system --gid 10001 app \
    && adduser --system --ingroup app --uid 10001 app \
    && chown -R app:app /app

USER app
WORKDIR /app/apps/api
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
  CMD python -c "import os, urllib.request; port = os.getenv('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3)"

ENTRYPOINT ["/app/entrypoint.sh"]
