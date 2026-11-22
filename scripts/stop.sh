#!/usr/bin/env bash
# Graceful shutdown: the worker requeues running jobs (renders resume from checkpoints) and kills its ffmpeg children.
source "$(dirname "$0")/_common.sh"
stop_one() {
  local name=$1 pidf="$RUN_DIR/$1.pid" timeout=${2:-30}
  if ! pid_alive "$pidf"; then echo "  $name not running"; rm -f "$pidf"; return; fi
  local pid; pid=$(cat "$pidf")
  echo "  stopping $name (pid $pid)…"
  kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  for _ in $(seq 1 $((timeout * 2))); do
    kill -0 "$pid" 2>/dev/null || { rm -f "$pidf"; echo "  $name stopped"; return; }
    sleep 0.5
  done
  c_yellow "  $name did not stop in ${timeout}s – killing"
  kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
  rm -f "$pidf"
}
echo "== Stopping BeatSync"
stop_one worker 40
stop_one backend 15
