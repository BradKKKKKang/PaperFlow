#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

if [[ -d "${NVM_DIR:-$HOME/.nvm}/versions/node" ]]; then
  NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -path '*/v20.*/bin' 2>/dev/null | sort -V | tail -n 1 || true)"
  if [[ -z "$NVM_NODE_BIN" ]]; then
    NVM_NODE_BIN="$(find "${NVM_DIR:-$HOME/.nvm}/versions/node" -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -n 1 || true)"
  fi
  if [[ -n "$NVM_NODE_BIN" ]]; then
    export PATH="$NVM_NODE_BIN:$PATH"
  fi
fi

echo "=== 1. VERIFY PYTHON ENGINE SYNTAX ==="
cd "$ROOT"
"$ROOT/.venv/bin/python" -m py_compile paperflow/api.py paperflow/cli.py

echo "=== 2. REBUILD RENDERER & ELECTRON PACKAGES ==="
SKIP_INSTALL=1 bash "$ROOT/desktop/scripts/build_ubuntu.sh"

echo "=== 3. STOP STALE DESKTOP INSTANCE, CLEAR CACHE, REINSTALL & RELAUNCH ==="
pkill -f '/tmp/\.mount_PaperF.*/paperflow' 2>/dev/null || true
pkill -f "$HOME/Applications/PaperFlow\.AppImage" 2>/dev/null || true
pkill -f "$HOME/Applications/PaperFlow-runtime/paperflow" 2>/dev/null || true
sleep 1
rm -rf "$HOME/.config/PaperFlow/Cache" "$HOME/.config/PaperFlow/Code Cache" "$HOME/.config/PaperFlow/GPUCache"

bash "$ROOT/desktop/scripts/install_desktop.sh"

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

if [[ -n "$FOUND_DISP" && -x "$HOME/.local/bin/paperflow" ]]; then
  nohup env DISPLAY="$FOUND_DISP" XDG_RUNTIME_DIR="$RUNTIME_DIR" "$HOME/.local/bin/paperflow" >/tmp/paperflow_desktop.log 2>&1 </dev/null &
  sleep 3
  ps -ef | grep -E 'PaperFlow\.AppImage|PaperFlow-runtime|/tmp/\.mount_PaperF' | grep -v grep | head -n 5 || true
fi

echo "REFRESH_DESKTOP_COMPLETE"
