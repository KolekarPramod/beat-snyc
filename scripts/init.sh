#!/usr/bin/env bash
# Initialize storage + SQLite schema (Alembic) and create the first admin if none exists.
# Non-interactive: BS_ADMIN_USER=admin BS_ADMIN_PASSWORD=... scripts/init.sh
source "$(dirname "$0")/_common.sh"
require_venv
mkdir -p "$BS_STORAGE_DIR"/{db,users,uploads,tmp,logs,run}
echo "== Applying database migrations"
(cd "$BACKEND" && "$VENV/bin/alembic" upgrade head)
if (cd "$BACKEND" && "$PY" -m app.cli has-admin); then
  echo "== Admin account already exists"
else
  echo "== Create the first administrator account"
  if [[ -n "${BS_ADMIN_USER:-}" && -n "${BS_ADMIN_PASSWORD:-}" ]]; then
    printf '%s\n' "$BS_ADMIN_PASSWORD" | (cd "$BACKEND" && "$PY" -m app.cli create-admin --username "$BS_ADMIN_USER" --password-stdin)
  else
    (cd "$BACKEND" && "$PY" -m app.cli create-admin)
  fi
fi
c_green "Initialization complete. Start with scripts/start.sh"
