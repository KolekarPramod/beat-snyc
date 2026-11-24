#!/usr/bin/env bash
# One-time native setup: Python venv + backend deps, npm deps + frontend build, .env.
source "$(dirname "$0")/_common.sh"
cd "$ROOT"

echo "== Checking system tools"
missing=0
for tool in ffmpeg ffprobe python3 node npm; do
  if command -v "$tool" >/dev/null; then echo "  ✓ $tool"; else c_red "  ✗ $tool not found"; missing=1; fi
done
if [[ $missing -eq 1 ]]; then
  c_red "Install the missing tools, e.g.:  sudo apt install ffmpeg python3-venv  and Node.js 18+ (https://nodejs.org or nvm)"
  exit 1
fi
python3 - <<'PY' || { c_red "Python 3.10+ required"; exit 1; }
import sys; assert sys.version_info >= (3, 10)
PY
node -e 'process.exit(parseInt(process.versions.node) >= 18 ? 0 : 1)' || { c_red "Node.js 18+ required"; exit 1; }
if command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
  echo "  ✓ NVIDIA GPU: $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
else
  c_yellow "  - no NVIDIA GPU detected: CPU encoding (x264/x265) will be used"
fi
ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libx264 || c_yellow "  ! ffmpeg lacks libx264 – install a full ffmpeg build"

echo "== Python environment ($VENV)"
[[ -x "$PY" ]] || python3 -m venv "$VENV"
"$PY" -m pip install --quiet --upgrade pip wheel
"$PY" -m pip install --quiet -r "$ROOT/requirements.txt"

echo "== Frontend dependencies + production build"
cd "$FRONTEND"
if [[ -f package-lock.json ]]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
npm run build
cd "$ROOT"

echo "== Optional AI model for the clip extractor (object tags)"
"$ROOT/scripts/fetch_models.sh" || c_yellow "  ! model download failed – the clip extractor works without object tags; retry with scripts/fetch_models.sh"

if [[ ! -f "$ROOT/.env" ]]; then
  cp "$ROOT/.env.example" "$ROOT/.env"
  echo "== Created .env from .env.example (edit to tune concurrency/limits)"
fi
c_green "Setup complete. Next: scripts/init.sh (database + first admin), then scripts/start.sh"
