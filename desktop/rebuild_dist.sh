#!/usr/bin/env bash
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -d "${NVM_DIR:-$HOME/.nvm}/versions/node" ]]; then
  NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -path '*/v20.*/bin' 2>/dev/null | sort -V | tail -n 1 || true)"
  if [[ -z "$NVM_NODE_BIN" ]]; then
    NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -n 1 || true)"
  fi
  if [[ -n "$NVM_NODE_BIN" ]]; then
    export PATH="$NVM_NODE_BIN:$PATH"
  fi
fi

cd "$DESKTOP_DIR"
rm -rf dist
npm run dist:linux
echo "=== BUILT ARTIFACTS ==="
ls -lh dist/
if command -v dpkg-deb >/dev/null 2>&1; then
  for deb in dist/paperflow_*_amd64.deb; do
    if [[ -f "$deb" ]]; then
      dpkg-deb -I "$deb" | head -n 20
      break
    fi
  done
fi
