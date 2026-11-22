#!/usr/bin/env bash
# Create another administrator: scripts/create-admin.sh [--username NAME]
source "$(dirname "$0")/_common.sh"
require_venv
cd "$BACKEND" && exec "$PY" -m app.cli create-admin "$@"
