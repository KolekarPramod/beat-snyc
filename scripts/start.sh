#!/usr/bin/env bash
# Start backend + worker in the background and print local/LAN URLs.
source "$(dirname "$0")/_common.sh"
require_venv
if ! (cd "$BACKEND" && "$PY" -m app.cli has-admin 2>/dev/null); then
  c_red "Database not initialized or no admin account – run scripts/init.sh first."
  exit 1
fi
[[ -f "$FRONTEND/dist/index.html" ]] || { c_yellow "Frontend not built – building now"; (cd "$FRONTEND" && npm run build); }
(cd "$BACKEND" && "$VENV/bin/alembic" upgrade head >/dev/null)

start_one() {  # name script
  local name=$1 script=$2 pidf="$RUN_DIR/$1.pid"
  if pid_alive "$pidf"; then echo "  $name already running (pid $(cat "$pidf"))"; return; fi
  nohup setsid "$ROOT/scripts/$script" >>"$LOG_DIR/$name.log" 2>&1 < /dev/null &
  echo $! > "$pidf"
  echo "  started $name (pid $!) → $LOG_DIR/$name.log"
}
echo "== Starting BeatSync"
start_one backend start-backend.sh
start_one worker start-worker.sh

scheme=http; [[ -n "${BS_SSL_CERTFILE:-}" ]] && scheme=https
for _ in $(seq 1 60); do
  if curl -sk "$scheme://127.0.0.1:$BS_PORT/api/health" >/dev/null 2>&1; then
    print_urls
    exit 0
  fi
  sleep 0.5
done
c_red "Backend did not become healthy – see $LOG_DIR/backend.log"
tail -n 30 "$LOG_DIR/backend.log" >&2 || true
exit 1
