#!/usr/bin/env bash
set -euo pipefail

ART_DIR="${1:-$HOME/Applications}"
APPIMAGE_SRC="$(find "$ART_DIR" -maxdepth 1 -name 'PaperFlow-*.AppImage' | head -n 1 || true)"
ICONS_SRC="$ART_DIR/icons"
SVG_SRC="$ART_DIR/icon.svg"

if [[ -z "$APPIMAGE_SRC" || ! -f "$APPIMAGE_SRC" ]]; then
  echo "Missing PaperFlow AppImage in $ART_DIR" >&2
  exit 1
fi

mkdir -p "$HOME/Applications" "$HOME/.local/bin" "$HOME/.local/share/applications"

APPIMAGE_DST="$HOME/Applications/PaperFlow.AppImage"
if [[ "$(realpath "$APPIMAGE_SRC")" != "$(realpath -m "$APPIMAGE_DST")" ]]; then
  cp -f "$APPIMAGE_SRC" "$APPIMAGE_DST"
fi
chmod +x "$APPIMAGE_DST"
ln -sf "$APPIMAGE_DST" "$HOME/.local/bin/paperflow"

if [[ -d "$ICONS_SRC" ]]; then
  for sz in 16 24 32 48 64 128 256 512; do
    if [[ -f "$ICONS_SRC/${sz}x${sz}.png" ]]; then
      mkdir -p "$HOME/.local/share/icons/hicolor/${sz}x${sz}/apps"
      cp -f "$ICONS_SRC/${sz}x${sz}.png" "$HOME/.local/share/icons/hicolor/${sz}x${sz}/apps/paperflow.png"
    fi
  done
fi

if [[ -f "$SVG_SRC" ]]; then
  mkdir -p "$HOME/.local/share/icons/hicolor/scalable/apps"
  cp -f "$SVG_SRC" "$HOME/.local/share/icons/hicolor/scalable/apps/paperflow.svg"
fi

DESKTOP_ENTRY="[Desktop Entry]
Version=1.0
Type=Application
Name=PaperFlow
GenericName=Robotics & AI Research Reader
Comment=Local-first Frontier Robotics & AI Paper Intelligence
Exec=$APPIMAGE_DST %U
Icon=paperflow
Terminal=false
Categories=Science;Education;Utility;
StartupNotify=true
StartupWMClass=PaperFlow
Keywords=paper;arxiv;robotics;ai;research;reader;
"

printf "%s" "$DESKTOP_ENTRY" > "$HOME/.local/share/applications/paperflow.desktop"
chmod +x "$HOME/.local/share/applications/paperflow.desktop"

if [[ -d "$HOME/Desktop" ]]; then
  printf "%s" "$DESKTOP_ENTRY" > "$HOME/Desktop/PaperFlow.desktop"
  chmod +x "$HOME/Desktop/PaperFlow.desktop"
  if command -v gio >/dev/null 2>&1; then
    gio set "$HOME/Desktop/PaperFlow.desktop" metadata::trusted true 2>/dev/null || true
  fi
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
fi

echo "INSTALLED_PAPERFLOW_DESKTOP_OK"
ls -lh "$APPIMAGE_DST" "$HOME/.local/share/applications/paperflow.desktop" "$HOME/.local/bin/paperflow"
