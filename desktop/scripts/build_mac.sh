#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "ERROR: build_mac.sh must be run on macOS (Darwin)." >&2
  exit 1
fi

ARCH_ARG="${1:-current}" # current | arm64 | x64 | universal
INSTALL_APP="${INSTALL_APP:-0}"

echo "=== 1. CHECK ICONS & SYNTAX ==="
cd "$DESKTOP_DIR"
node -v
npm -v
node -c main.js
node -c preload.js
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  "$ROOT/.venv/bin/python" scripts/generate_icons.py
else
  python3 scripts/generate_icons.py
fi

echo "=== 2. INSTALL ELECTRON & BUILD FRONTEND RENDERER ==="
npm install --no-audit --no-fund
node scripts/prepare_renderer.js --build

echo "=== 3. PACKAGE MACOS APP (.dmg & .zip) ==="
rm -rf dist
case "$ARCH_ARG" in
  arm64)
    npm run dist:mac:arm64
    ;;
  x64)
    npm run dist:mac:x64
    ;;
  universal|all)
    npm run dist:mac
    ;;
  current)
    if [[ "$(uname -m)" == "arm64" ]]; then
      npm run dist:mac:arm64
    else
      npm run dist:mac:x64
    fi
    ;;
  *)
    echo "Usage: $0 [current|arm64|x64|all]" >&2
    exit 1
    ;;
esac

echo "=== 4. SEED LOCAL REPO ROOT FOR MACOS APP ==="
MAC_CFG_DIR="$HOME/Library/Application Support/PaperFlow"
mkdir -p "$MAC_CFG_DIR"
python3 - "$MAC_CFG_DIR/config.json" "$ROOT" <<'PY'
import json
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
repo_root = sys.argv[2]
data = {}
if cfg_path.is_file():
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
data.pop("serverUrl", None)
data["repoRoot"] = repo_root
cfg_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY

if [[ "$INSTALL_APP" == "1" ]]; then
  APP_BUNDLE="$(find "$DESKTOP_DIR/dist" -maxdepth 2 -name "PaperFlow.app" | head -n 1 || true)"
  if [[ -n "$APP_BUNDLE" && -d "$APP_BUNDLE" ]]; then
    echo "Installing $APP_BUNDLE -> /Applications/PaperFlow.app"
    rm -rf /Applications/PaperFlow.app
    cp -a "$APP_BUNDLE" /Applications/PaperFlow.app
  fi
fi

echo "=== BUILT MACOS ARTIFACTS ==="
ls -lh "$DESKTOP_DIR/dist/"
