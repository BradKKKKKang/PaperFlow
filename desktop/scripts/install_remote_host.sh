#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESKTOP_REPO="$(cd "$SCRIPT_DIR/.." && pwd)"
RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

APPIMAGE_SRC="$DESKTOP_REPO/dist/PaperFlow-1.0.0-x86_64.AppImage"
DEB_SRC="$DESKTOP_REPO/dist/paperflow_1.0.0_amd64.deb"
UNPACKED_SRC="$DESKTOP_REPO/dist/linux-unpacked"
ICONS_SRC="$DESKTOP_REPO/assets/icons"
SVG_SRC="$DESKTOP_REPO/assets/icon.svg"

mkdir -p "$HOME/Applications" "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.config/PaperFlow"

cp -f "$APPIMAGE_SRC" "$HOME/Applications/PaperFlow-1.0.0-x86_64.AppImage"
if [[ -f "$DEB_SRC" ]]; then
  cp -f "$DEB_SRC" "$HOME/Applications/paperflow_1.0.0_amd64.deb"
fi
chmod +x "$HOME/Applications/PaperFlow-1.0.0-x86_64.AppImage"
ln -sf "$HOME/Applications/PaperFlow-1.0.0-x86_64.AppImage" "$HOME/Applications/PaperFlow.AppImage"

# Check FUSE support on Linux: use AppImage if libfuse2 + /dev/fuse works, else unpacked runtime
EXEC_BIN="$HOME/Applications/PaperFlow.AppImage"
LAUNCH_MODE="appimage"
if ! dpkg -s libfuse2 >/dev/null 2>&1 || [[ ! -r /dev/fuse ]]; then
  echo "libfuse2 or /dev/fuse unavailable; installing zero-FUSE unpacked runtime to ~/Applications/PaperFlow-runtime"
  rm -rf "$HOME/Applications/PaperFlow-runtime"
  cp -a "$UNPACKED_SRC" "$HOME/Applications/PaperFlow-runtime"
  EXEC_BIN="$HOME/Applications/PaperFlow-runtime/paperflow"
  LAUNCH_MODE="unpacked"
fi

ln -sf "$EXEC_BIN" "$HOME/.local/bin/paperflow"

# Install icons
for sz in 16 24 32 48 64 128 256 512; do
  if [[ -f "$ICONS_SRC/${sz}x${sz}.png" ]]; then
    mkdir -p "$HOME/.local/share/icons/hicolor/${sz}x${sz}/apps"
    cp -f "$ICONS_SRC/${sz}x${sz}.png" "$HOME/.local/share/icons/hicolor/${sz}x${sz}/apps/paperflow.png"
  fi
done
if [[ -f "$SVG_SRC" ]]; then
  mkdir -p "$HOME/.local/share/icons/hicolor/scalable/apps"
  cp -f "$SVG_SRC" "$HOME/.local/share/icons/hicolor/scalable/apps/paperflow.svg"
fi

# Pre-seed local loopback backend (still editable anytime via Ctrl+,)
if [[ ! -f "$HOME/.config/PaperFlow/config.json" ]]; then
  cat > "$HOME/.config/PaperFlow/config.json" <<'JSON'
{
  "serverUrl": "http://127.0.0.1:8765",
  "minimizeToTray": true,
  "zoomFactor": 1.0,
  "windowBounds": {
    "width": 1440,
    "height": 920,
    "isMaximized": false
  }
}
JSON
fi

DESKTOP_ENTRY="[Desktop Entry]
Version=1.0
Type=Application
Name=PaperFlow
GenericName=Robotics & AI Research Reader
Comment=Local-first Frontier Robotics & AI Paper Intelligence
Exec=$EXEC_BIN %U
Icon=paperflow
Terminal=false
Categories=Science;
StartupNotify=true
StartupWMClass=PaperFlow
Keywords=paper;arxiv;robotics;ai;research;reader;
"

printf "%s" "$DESKTOP_ENTRY" > "$HOME/.local/share/applications/paperflow.desktop"
chmod +x "$HOME/.local/share/applications/paperflow.desktop"

# Detect actual Desktop directory (handles ~/Desktop and localized desktop folders)
DESK_DIR=""
if command -v xdg-user-dir >/dev/null 2>&1; then
  DESK_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
if [[ -z "$DESK_DIR" || ! -d "$DESK_DIR" || "$DESK_DIR" == "$HOME" ]]; then
  for cand in "$HOME/Desktop" "$HOME/桌面"; do
    if [[ -d "$cand" ]]; then
      DESK_DIR="$cand"
      break
    fi
  done
fi

DESK_FILE=""
if [[ -n "$DESK_DIR" && -d "$DESK_DIR" ]]; then
  DESK_FILE="$DESK_DIR/PaperFlow.desktop"
  printf "%s" "$DESKTOP_ENTRY" > "$DESK_FILE"
  chmod +x "$DESK_FILE"
  if command -v gio >/dev/null 2>&1; then
    XDG_RUNTIME_DIR="$RUNTIME_DIR" gio set "$DESK_FILE" metadata::trusted true 2>/dev/null || true
  fi
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
fi

echo "=== DESKTOP INSTALL SUMMARY ==="
echo "LAUNCH_MODE=$LAUNCH_MODE"
echo "EXEC_BIN=$EXEC_BIN"
echo "APP_MENU=$HOME/.local/share/applications/paperflow.desktop"
echo "DESKTOP_ICON=${DESK_FILE:-none}"
if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$HOME/.local/share/applications/paperflow.desktop" && echo "DESKTOP_FILE_VALID"
fi
ls -lh "$HOME/Applications/PaperFlow.AppImage" "$HOME/.local/bin/paperflow" "$HOME/.local/share/applications/paperflow.desktop" ${DESK_FILE:+"$DESK_FILE"}

echo "=== DESKTOP SMOKE TEST ==="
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

if [[ -n "$FOUND_DISP" ]]; then
  echo "Testing on DISPLAY=$FOUND_DISP"
  DISPLAY="$FOUND_DISP" XDG_RUNTIME_DIR="$RUNTIME_DIR" timeout 30 "$EXEC_BIN" --smoke-test || \
  DISPLAY="$FOUND_DISP" XDG_RUNTIME_DIR="$RUNTIME_DIR" timeout 30 "$EXEC_BIN" --no-sandbox --smoke-test
elif command -v xvfb-run >/dev/null 2>&1; then
  echo "Testing via xvfb-run"
  XDG_RUNTIME_DIR="$RUNTIME_DIR" timeout 30 xvfb-run -a "$EXEC_BIN" --smoke-test
else
  echo "No active X11 display found; checking binary linkage"
  ldd "$UNPACKED_SRC/paperflow" | grep "not found" && exit 1 || echo "ALL_SHARED_LIBS_RESOLVED"
fi
