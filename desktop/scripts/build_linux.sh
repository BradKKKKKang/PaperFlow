#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd "$DESKTOP/.." && pwd)"

if [[ -d "${NVM_DIR:-$HOME/.nvm}/versions/node" ]]; then
  NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -path '*/v20.*/bin' 2>/dev/null | sort -V | tail -n 1 || true)"
  if [[ -z "$NVM_NODE_BIN" ]]; then
    NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -n 1 || true)"
  fi
  if [[ -n "$NVM_NODE_BIN" ]]; then
    export PATH="$NVM_NODE_BIN:$PATH"
  fi
fi

echo "=== 1. OPTIONAL X ADAPTER SMOKE TEST ==="
RSSHUB_URL="${RSSHUB_BASE_URL:-http://127.0.0.1:1200}"
if [[ -x "$ROOT/.venv/bin/python" && -f "$ROOT/data/paperflow.db" ]] && curl -fsS "${RSSHUB_URL}/healthz" >/dev/null 2>&1; then
  cd "$ROOT"
  PAPERFLOW_ROOT="$ROOT" RSSHUB_TEST_URL="$RSSHUB_URL" "$ROOT/.venv/bin/python" - <<'PY'
import os
import time
from pathlib import Path
from paperflow.pipeline.watchlist_evolver import WatchlistStore, XSocialAdapter, SocialBackendConfig

store = WatchlistStore(Path(os.environ["PAPERFLOW_ROOT"]) / "data" / "paperflow.db")
cfg = SocialBackendConfig(rsshub_base_url=os.environ["RSSHUB_TEST_URL"])
t0 = time.time()
items, warnings = XSocialAdapter(store, cfg).fetch()
dt = round(time.time() - t0, 2)
x_sources = store.list_sources(kind="x_account") + store.list_sources(kind="x_topic")
max_fail = max((x.consecutive_failures for x in x_sources), default=0)
print("X_FETCH_RESULT", {
    "elapsed_s": dt,
    "items": len(items),
    "warnings": warnings,
    "x_sources": len(x_sources),
    "max_consecutive_failures": max_fail,
})
PY
else
  echo "Skipping optional X adapter smoke test (no local DB or RSSHub at ${RSSHUB_URL})."
fi

echo "=== 2. SYNTAX CHECK & ICON GENERATION ==="
cd "$DESKTOP"
node -v
npm -v
node -c main.js
node -c preload.js
if [[ -x "$ROOT/.venv/bin/python" ]] && "$ROOT/.venv/bin/python" -c "import PIL" >/dev/null 2>&1; then
  "$ROOT/.venv/bin/python" scripts/generate_icons.py
else
  python3 scripts/generate_icons.py
fi
ls -lh assets/icons/

echo "=== 3. INSTALL ELECTRON & CHECK GLIBC COMPAT ==="
npm install --no-audit --no-fund
echo "Max required GLIBC symbols in Electron binary:"
objdump -T node_modules/electron/dist/electron | grep -oE 'GLIBC_[0-9.]+' | sort -Vu | tail -n 8 || true

echo "=== 4. BUNDLE FRONTEND & BUILD LINUX APPIMAGE + DEB ==="
rm -rf dist
npm run dist:linux

echo "=== 5. BUILD ARTIFACTS ==="
ls -lh dist/
