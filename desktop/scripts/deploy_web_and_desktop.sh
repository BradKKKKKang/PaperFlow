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

echo "=== 1. BUILD WEB FRONTEND ==="
cd "$ROOT/web"
npm run build

echo "=== 2. RESTART PAPERFLOW SERVICE ==="
if command -v systemctl >/dev/null 2>&1 && XDG_RUNTIME_DIR="$RUNTIME_DIR" systemctl --user list-unit-files paperflow.service >/dev/null 2>&1; then
  XDG_RUNTIME_DIR="$RUNTIME_DIR" systemctl --user restart paperflow.service
  for _ in $(seq 1 20); do
    if curl -fsS "${SERVER_URL}/api/health" >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done
else
  echo "paperflow.service not registered in systemd --user; skipping service restart."
fi

echo "=== 3. REBUILD DESKTOP ELECTRON PACKAGES ==="
cd "$ROOT/desktop"
node -c main.js
node -c preload.js
rm -rf dist
npm run dist:linux

echo "=== 4. REFRESH LOCAL DESKTOP ENTRY ==="
bash "$ROOT/desktop/scripts/install_remote_host.sh"
