#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_ROOT}/.venv/bin/python"

if [[ ! -x "$PYTHON" ]]; then
  echo "Virtual environment not found at ${PYTHON}. See docs/DEVELOPMENT_SETUP.md." >&2
  exit 1
fi

trap 'kill 0' EXIT

"$PYTHON" -m uvicorn app.main:app --app-dir "${REPO_ROOT}/services/ai-engine" --host 127.0.0.1 --port 8001 &
"$PYTHON" -m uvicorn app.main:app --app-dir "${REPO_ROOT}/apps/api" --host 127.0.0.1 --port 8000 &
wait
