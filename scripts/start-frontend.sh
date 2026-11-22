#!/usr/bin/env bash
# Vite dev server with hot reload on 0.0.0.0:5173 (proxies /api and /ws to the backend).
# Not needed in normal use: the backend already serves the built frontend on port $BS_PORT.
source "$(dirname "$0")/_common.sh"
cd "$FRONTEND"
export BS_BACKEND_URL="http://127.0.0.1:$BS_PORT"
exec npm run dev
