#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"

if [[ -d "${NVM_DIR:-$HOME/.nvm}/versions/node" ]]; then
  NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -path '*/v20.*/bin' 2>/dev/null | sort -V | tail -n 1 || true)"
  if [[ -z "$NVM_NODE_BIN" ]]; then
    NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -n 1 || true)"
  fi
  if [[ -n "$NVM_NODE_BIN" ]]; then
    export PATH="$NVM_NODE_BIN:$PATH"
  fi
fi

echo "=== 1. CHECK DESKTOP SYNTAX & GENERATE ICONS ==="
cd "$DESKTOP_DIR"
node -v
npm -v
node -c main.js
node -c preload.js
if [[ -x "$ROOT/.venv/bin/python" ]] && "$ROOT/.venv/bin/python" -c "import PIL" >/dev/null 2>&1; then
  "$ROOT/.venv/bin/python" scripts/generate_icons.py
else
  python3 scripts/generate_icons.py
fi

echo "=== 2. INSTALL ELECTRON & BUNDLE FRONTEND RENDERER ==="
npm install --no-audit --no-fund
node scripts/prepare_renderer.js --build

echo "=== 3. BUILD UBUNTU APPIMAGE + DEB ==="
rm -rf dist
npm run dist:linux

echo "=== 4. BUILT ARTIFACTS ==="
ls -lh dist/

if [[ "${SKIP_INSTALL:-0}" != "1" ]]; then
  echo "=== 5. INSTALL LOCAL UBUNTU DESKTOP ENTRY ==="
  bash "$DESKTOP_DIR/scripts/install_desktop.sh"
fi
