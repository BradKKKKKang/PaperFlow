#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
SERVER_URL="${PAPERFLOW_SERVER_URL:-http://127.0.0.1:8765}"

if [[ -d "${NVM_DIR:-$HOME/.nvm}/versions/node" ]]; then
  NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -path '*/v20.*/bin' 2>/dev/null | sort -V | tail -n 1 || true)"
  if [[ -z "$NVM_NODE_BIN" ]]; then
    NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -n 1 || true)"
  fi
  if [[ -n "$NVM_NODE_BIN" ]]; then
    export PATH="$NVM_NODE_BIN:$PATH"
  fi
fi

echo "=== 1. RESTART PAPERFLOW BACKEND & VERIFY NO-CACHE HEADER ==="
cd "$ROOT"
"$ROOT/.venv/bin/python" -m py_compile paperflow/api.py
if command -v systemctl >/dev/null 2>&1 && XDG_RUNTIME_DIR="$RUNTIME_DIR" systemctl --user list-unit-files paperflow.service >/dev/null 2>&1; then
  XDG_RUNTIME_DIR="$RUNTIME_DIR" systemctl --user restart paperflow.service
fi
for _ in $(seq 1 20); do
  if curl -fsS "${SERVER_URL}/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
curl -sSI "${SERVER_URL}/" | grep -iE '^(HTTP/|cache-control:|etag:)' || true

echo "=== 2. REBUILD ELECTRON PACKAGES ==="
cd "$ROOT/desktop"
node -c main.js
node -c preload.js
rm -rf dist
npm run dist:linux

echo "=== 3. STOP STALE ELECTRON INSTANCE, CLEAR DISK CACHE, REINSTALL & RELAUNCH ==="
# Stop ONLY the Electron desktop AppImage process (never the PaperFlow Python backend)
pkill -f '/tmp/\.mount_PaperF.*/paperflow' 2>/dev/null || true
pkill -f "$HOME/Applications/PaperFlow\.AppImage" 2>/dev/null || true
sleep 1
rm -rf "$HOME/.config/PaperFlow/Cache" "$HOME/.config/PaperFlow/Code Cache" "$HOME/.config/PaperFlow/GPUCache"

bash "$ROOT/desktop/scripts/install_remote_host.sh"

# Relaunch fresh PaperFlow desktop window cleanly on the active X11 display if present
FOUND_DISP="${DISPLAY:-}"
if [[ -z "$FOUND_DISP" ]]; then
  for sock in /tmp/.X11-unix/X*; do
    if [[ -S "$sock" ]]; then
      NUM="${sock##*X}"
      FOUND_DISP=":$NUM"
      break
    fi
  done
fi

if [[ -n "$FOUND_DISP" && -x "$HOME/Applications/PaperFlow.AppImage" ]]; then
  nohup env DISPLAY="$FOUND_DISP" XDG_RUNTIME_DIR="$RUNTIME_DIR" "$HOME/Applications/PaperFlow.AppImage" >/tmp/paperflow_desktop.log 2>&1 </dev/null &
  sleep 3
  ps -ef | grep -E 'PaperFlow\.AppImage|/tmp/\.mount_PaperF' | grep -v grep | head -n 5 || true
fi

echo "REFRESH_DESKTOP_COMPLETE"
