#!/usr/bin/env bash
# Show process state, URLs, queue depths and disk space.
source "$(dirname "$0")/_common.sh"
require_venv
for n in backend worker; do
  if pid_alive "$RUN_DIR/$n.pid"; then c_green "  $n: running (pid $(cat "$RUN_DIR/$n.pid"))"; else c_yellow "  $n: stopped"; fi
done
if pid_alive "$RUN_DIR/backend.pid"; then print_urls; fi
cd "$BACKEND" && "$PY" - <<'PY'
from app.core.db import init_engine
from app.jobs.queue import queue_depths
from app.services.storage import disk_free_gb
init_engine()
for q, c in queue_depths().items():
    print(f"  queue {q:12} running={c.get('running', 0)} queued={c.get('queued', 0)}")
print(f"  disk free: {disk_free_gb():.1f} GB")
PY
