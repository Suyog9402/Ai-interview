#!/bin/sh
set -e

echo "[startup] Running Alembic database migrations..."
if ! alembic upgrade head; then
  echo "[startup] ERROR: Alembic migration failed." >&2
  if [ "${ENVIRONMENT:-development}" = "production" ]; then
    echo "[startup] Exiting because ENVIRONMENT=production." >&2
    exit 1
  fi
  echo "[startup] Continuing in non-production mode." >&2
fi

echo "[startup] Starting FastAPI server on 0.0.0.0:${PORT:-8000}..."
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
