#!/usr/bin/env bash
# API + built frontend on 0.0.0.0:$BS_PORT (foreground). Use --reload for development.
source "$(dirname "$0")/_common.sh"
require_venv
cd "$BACKEND"
args=(app.main:app --host "$BS_HOST" --port "$BS_PORT" --workers 1 --timeout-graceful-shutdown 10)
[[ -n "${BS_SSL_CERTFILE:-}" ]] && args+=(--ssl-certfile "$BS_SSL_CERTFILE" --ssl-keyfile "$BS_SSL_KEYFILE")
[[ "${1:-}" == "--reload" ]] && args+=(--reload --reload-dir "$BACKEND/app")
exec "$VENV/bin/uvicorn" "${args[@]}"
