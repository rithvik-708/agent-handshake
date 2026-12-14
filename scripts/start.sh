#!/bin/sh
# Container entrypoint: migrate, then serve. The app seeds the demo founders on startup only
# when the agents table is empty (AUTO_SEED), so restarts and redeploys keep existing data.
set -e
alembic upgrade head
export AUTO_SEED="${AUTO_SEED:-true}"
# One worker: the live-feed event bus lives in process memory.
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" --workers 1 --proxy-headers --forwarded-allow-ips='*'
