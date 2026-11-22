#!/usr/bin/env bash
# Development: backend with auto-reload + worker + Vite dev server (hot reload). Ctrl+C stops all.
source "$(dirname "$0")/_common.sh"
require_venv
pids=()
cleanup() { for p in "${pids[@]}"; do kill -TERM -- "-$p" 2>/dev/null || kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT INT TERM
setsid "$ROOT/scripts/start-backend.sh" --reload & pids+=($!)
setsid "$ROOT/scripts/start-worker.sh" & pids+=($!)
setsid "$ROOT/scripts/start-frontend.sh" & pids+=($!)
sleep 4
print_urls
echo "  Dev UI (hot reload): http://localhost:5173  (and port 5173 on the LAN addresses above)"
wait
