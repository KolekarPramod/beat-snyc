#!/usr/bin/env bash
# Background job supervisor (media, analysis, render, preview, maintenance queues) – foreground.
source "$(dirname "$0")/_common.sh"
require_venv
cd "$BACKEND"
exec "$PY" -m app.jobs.worker
