#!/usr/bin/env python3
"""Render desktop/assets/icon.svg into crisp multi-size PNG icons (16..1024) for macOS & Ubuntu."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SIZES = [16, 24, 32, 48, 64, 128, 256, 512, 1024]


def render_with_rsvg(svg_path: Path, out_dir: Path, master_png: Path) -> bool:
    rsvg = shutil.which("rsvg-convert")
    if not rsvg:
        return False
    for size in SIZES:
        subprocess.run(
            [rsvg, "-w", str(size), "-h", str(size), str(svg_path), "-o", str(out_dir / f"{size}x{size}.png")],
            check=True,
        )
    shutil.copy2(out_dir / "1024x1024.png", master_png)
    return True


def _chrome_screenshot(chrome: str, html_path: Path, out_png: Path, size: int) -> None:
    subprocess.run(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--hide-scrollbars",
            "--force-device-scale-factor=1",
            "--default-background-color=00000000",
            f"--window-size={size},{size}",
            f"--screenshot={out_png}",
            html_path.as_uri(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def render_with_chrome(svg_path: Path, out_dir: Path, master_png: Path) -> bool:
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not chrome:
        return False
    svg_text = svg_path.read_text(encoding="utf-8")
    try:
        from PIL import Image  # type: ignore

        has_pil = True
    except Exception:
        has_pil = False

    with tempfile.TemporaryDirectory(prefix="pf_icon_") as tmp:
        tmp_dir = Path(tmp)
        if has_pil:
            html_path = tmp_dir / "icon_1024.html"
            html_path.write_text(
                "<!doctype html><html><head><style>"
                "html,body{margin:0;padding:0;width:1024px;height:1024px;background:transparent;overflow:hidden;}"
                "svg{display:block;width:1024px;height:1024px;}"
                "</style></head><body>" + svg_text + "</body></html>",
                encoding="utf-8",
            )
            tmp_master = tmp_dir / "master_1024.png"
            _chrome_screenshot(chrome, html_path, tmp_master, 1024)
            img = Image.open(tmp_master).convert("RGBA")
            if img.size != (1024, 1024):
                img = img.crop((0, 0, min(1024, img.width), min(1024, img.height)))
            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
            for size in SIZES:
                img.resize((size, size), resample).save(out_dir / f"{size}x{size}.png", format="PNG", optimize=True)
            shutil.copy2(out_dir / "1024x1024.png", master_png)
        else:
            for size in SIZES:
                html_path = tmp_dir / f"icon_{size}.html"
                html_path.write_text(
                    "<!doctype html><html><head><style>"
                    f"html,body{{margin:0;padding:0;width:{size}px;height:{size}px;background:transparent;overflow:hidden;}}"
                    f"svg{{display:block;width:{size}px;height:{size}px;}}"
                    "</style></head><body>" + svg_text + "</body></html>",
                    encoding="utf-8",
                )
                _chrome_screenshot(chrome, html_path, out_dir / f"{size}x{size}.png", size)
            shutil.copy2(out_dir / "1024x1024.png", master_png)
    return True


def render_from_existing_png(out_dir: Path, master_png: Path) -> bool:
    """Fallback using PIL to ensure 1024x1024 master PNG exists when SVG renderers are absent."""
    source_png = out_dir / "1024x1024.png"
    if not source_png.is_file():
        source_png = out_dir / "512x512.png"
    if not source_png.is_file():
        return False
    try:
        from PIL import Image  # type: ignore
    except Exception:
        return False

    img = Image.open(source_png).convert("RGBA")
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    for size in SIZES:
        dst = out_dir / f"{size}x{size}.png"
        if not dst.is_file():
            img.resize((size, size), resample).save(dst, format="PNG", optimize=True)
    img.resize((1024, 1024), resample).save(master_png, format="PNG", optimize=True)
    return True


def main() -> int:
    desktop_dir = Path(__file__).resolve().parent.parent
    svg_path = desktop_dir / "assets" / "icon.svg"
    if not svg_path.exists():
        svg_path = desktop_dir.parent / "web" / "public" / "icon.svg"
    out_dir = desktop_dir / "assets" / "icons"
    out_dir.mkdir(parents=True, exist_ok=True)
    master_png = desktop_dir / "assets" / "icon.png"

    if render_with_rsvg(svg_path, out_dir, master_png):
        print(f"Rendered {len(SIZES)} PNG icons + icon.png via rsvg-convert -> {out_dir}")
        return 0
    if render_with_chrome(svg_path, out_dir, master_png):
        print(f"Rendered {len(SIZES)} PNG icons + icon.png via headless Chrome -> {out_dir}")
        return 0
    if render_from_existing_png(out_dir, master_png):
        print(f"Ensured {len(SIZES)} PNG icons + icon.png via PIL fallback -> {out_dir}")
        return 0

    print("ERROR: Neither rsvg-convert, google-chrome, nor existing PNG + PIL is available.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
