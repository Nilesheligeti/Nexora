#!/bin/sh
set -eu

if [ "${RUN_MIGRATIONS:-true}" = "true" ] && [ -n "${DATABASE_URL:-}" ]; then
  echo "[agentforge-api] Running Alembic database migrations..."
  alembic upgrade head
fi

HOST="${API_HOST:-0.0.0.0}"
PORT="${PORT:-${API_PORT:-8000}}"
WORKERS="${UVICORN_WORKERS:-2}"

exec uvicorn app.main:app \
  --host "$HOST" \
  --port "$PORT" \
  --workers "$WORKERS" \
  --proxy-headers \
  --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
  --no-access-log
