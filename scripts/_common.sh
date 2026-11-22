#!/usr/bin/env bash
# Shared helpers for BeatSync scripts (sourced, not executed).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND="$ROOT/backend"
FRONTEND="$ROOT/frontend"
VENV="$BACKEND/.venv"
PY="$VENV/bin/python"

# load .env (BS_* settings) so scripts and the app agree
if [[ -f "$ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source <(grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$ROOT/.env")
  set +a
fi
export BS_STORAGE_DIR="${BS_STORAGE_DIR:-$ROOT/storage}"
export BS_HOST="${BS_HOST:-0.0.0.0}"
export BS_PORT="${BS_PORT:-8000}"
export PYTHONPATH="$BACKEND${PYTHONPATH:+:$PYTHONPATH}"
RUN_DIR="$BS_STORAGE_DIR/run"
LOG_DIR="$BS_STORAGE_DIR/logs"
mkdir -p "$RUN_DIR" "$LOG_DIR"

c_green() { printf '\033[32m%s\033[0m\n' "$*"; }
c_yellow() { printf '\033[33m%s\033[0m\n' "$*"; }
c_red() { printf '\033[31m%s\033[0m\n' "$*" >&2; }

require_venv() {
  if [[ ! -x "$PY" ]]; then
    c_red "Python environment missing – run scripts/setup.sh first."
    exit 1
  fi
}

pid_alive() { [[ -f "$1" ]] && kill -0 "$(cat "$1")" 2>/dev/null; }

print_urls() {
  local scheme=http
  [[ -n "${BS_SSL_CERTFILE:-}" ]] && scheme=https
  echo
  c_green "BeatSync is running"
  echo "  Local:  $scheme://localhost:$BS_PORT"
  local ips
  ips=$(cd "$BACKEND" && "$PY" -c "from app.core.lan import lan_ips; print(' '.join(lan_ips()))" 2>/dev/null || true)
  if [[ -n "$ips" ]]; then
    for ip in $ips; do echo "  LAN:    $scheme://$ip:$BS_PORT   ← open this on laptops/phones on the same Wi-Fi"; done
  else
    c_yellow "  (no LAN interface detected – only local access)"
  fi
  echo "  API docs: $scheme://localhost:$BS_PORT/api/docs"
  echo "  Logs:   $LOG_DIR"
  echo
}
