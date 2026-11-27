import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  Download,
  Layers,
  Maximize2,
  Moon,
  PenTool,
  RefreshCw,
  RotateCcw,
  Sparkles,
  Sun,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";

export type DiagramStyle = "paper-figure" | "sketchnote";
export type DiagramStatus = "none" | "pending" | "done" | "failed";

export interface DiagramCardProps {
  itemId: string;
  title: string;
  svg?: string | null;
  style?: DiagramStyle;
  status?: DiagramStatus;
  updatedAt?: string;
  theme?: "light" | "dark";
  aiName?: string;
  onGenerate: (style: DiagramStyle, options?: { force?: boolean }) => Promise<void>;
  className?: string;
}

const STYLE_ELEMENT_ID = "pf-diagram-card-styles";

const DIAGRAM_CARD_CSS = `
/* === PaperFlow Visual Method Diagram Card (Apple HIG + Glassmorphism) === */
.pf-diag-sheet {
  background: var(--bg-surface);
  border: 1px solid var(--border);
  border-radius: 16px;
  padding: 18px 20px 16px;
  margin-bottom: 20px;
  box-shadow: var(--shadow-sm);
}

.pf-diag-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 13px;
}

.pf-diag-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.pf-diag-title-group h2 {
  margin: 0;
  font-size: 15.5px;
  font-weight: 650;
  color: var(--text-primary);
  text-wrap: balance;
}

.pf-diag-tag {
  display: inline-flex;
  align-items: center;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  background: var(--bg-subtle);
  color: var(--text-secondary);
  border: 1px solid var(--border);
}

.pf-diag-controls {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.pf-diag-style-seg button {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.pf-diag-theme-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--bg-subtle);
  color: var(--text-secondary);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease, transform 0.1s ease-out;
}

.pf-diag-theme-toggle:hover {
  background: var(--bg-subtle-hover);
  color: var(--text-primary);
  border-color: var(--border-strong);
}

.pf-diag-theme-toggle:active {
  transform: scale(0.97);
}

.pf-diag-theme-toggle.active {
  background: var(--bg-selected);
  border-color: rgba(10, 132, 255, 0.32);
  color: var(--accent);
  font-weight: 600;
}

.pf-diag-btn-primary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 13px;
  border-radius: 999px;
  border: 1px solid transparent;
  background: var(--accent);
  color: #ffffff;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: var(--shadow-sm);
  transition: background 0.15s ease, transform 0.1s ease-out;
}

.pf-diag-btn-primary:hover {
  background: var(--accent-hover);
}

.pf-diag-btn-primary:active {
  transform: scale(0.97);
}

.pf-diag-btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.pf-diag-stage {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  border-radius: 13px;
  overflow: hidden;
  border: 1px solid var(--border);
  background: var(--bg-canvas);
  cursor: zoom-in;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.pf-diag-stage:hover {
  border-color: var(--border-strong);
  box-shadow: var(--shadow-sm);
}

.pf-diag-stage.style-paper-figure {
  background: #ffffff;
}

.pf-diag-stage.style-sketchnote {
  background: #fffdf7;
}

.pf-diag-stage.style-paper-figure.adapt-dark {
  background: #141417;
  border-color: rgba(255, 255, 255, 0.11);
}

.pf-diag-stage.style-sketchnote.adapt-dark {
  background: #191815;
  border-color: rgba(255, 248, 232, 0.12);
}

[data-theme="dark"] .pf-diag-stage.style-paper-figure:not(.adapt-dark) {
  background: #ffffff;
  border-color: rgba(255, 255, 255, 0.14);
}

[data-theme="dark"] .pf-diag-stage.style-sketchnote:not(.adapt-dark) {
  background: #fffdf7;
  border-color: rgba(255, 245, 220, 0.16);
}

.pf-diag-svg-wrap {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
}

.pf-diag-svg-wrap svg {
  width: 100%;
  height: 100%;
  display: block;
}

.pf-diag-zoom-hint {
  position: absolute;
  right: 10px;
  bottom: 10px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 10px;
  border-radius: 999px;
  background: rgba(24, 24, 27, 0.72);
  color: #f5f5f7;
  font-size: 11px;
  font-weight: 500;
  border: 1px solid rgba(255, 255, 255, 0.16);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.24), inset 0 1px 0 rgba(255, 255, 255, 0.18);
  backdrop-filter: blur(12px) saturate(160%);
  -webkit-backdrop-filter: blur(12px) saturate(160%);
  opacity: 0;
  transform: translateY(3px);
  transition: opacity 0.16s ease-out, transform 0.16s ease-out;
  pointer-events: none;
}

.pf-diag-stage:hover .pf-diag-zoom-hint {
  opacity: 1;
  transform: translateY(0);
}

.pf-diag-overlay-busy {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  background: var(--bg-bar);
  backdrop-filter: blur(14px) saturate(150%);
  -webkit-backdrop-filter: blur(14px) saturate(150%);
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 500;
  z-index: 4;
}

.pf-diag-skeleton {
  width: 100%;
  aspect-ratio: 16 / 9;
  border-radius: 13px;
  border: 1px dashed var(--border-strong);
  background: var(--bg-canvas);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 24px;
  text-align: center;
  position: relative;
  overflow: hidden;
}

.pf-diag-skeleton.loading::after {
  content: "";
  position: absolute;
  inset: 0;
  background: linear-gradient(
    110deg,
    transparent 30%,
    rgba(0, 113, 227, 0.08) 50%,
    transparent 70%
  );
  animation: pf-diag-shimmer 1.6s infinite linear;
}

@keyframes pf-diag-shimmer {
  from {
    transform: translateX(-100%);
  }
  to {
    transform: translateX(100%);
  }
}

.pf-diag-empty-title {
  margin: 0;
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
  text-wrap: balance;
}

.pf-diag-empty-sub {
  margin: 0;
  max-width: 460px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--text-secondary);
  text-wrap: pretty;
}

.pf-diag-empty-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: center;
  margin-top: 2px;
}

.pf-diag-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 12px;
  margin-bottom: 10px;
  border-radius: 10px;
  background: rgba(239, 68, 68, 0.1);
  border: 1px solid rgba(239, 68, 68, 0.25);
  color: #dc2626;
  font-size: 12.5px;
}

[data-theme="dark"] .pf-diag-error {
  color: #fca5a5;
}

.pf-diag-error-left {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
}

.pf-diag-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 9px;
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  color: var(--text-muted);
}

/* === Fullscreen Apple QuickLook Lightbox (Frosted Glass Chrome) === */
.pf-lb-backdrop {
  position: fixed;
  inset: 0;
  z-index: 80;
  background: rgba(10, 10, 12, 0.76);
  backdrop-filter: saturate(160%) blur(20px);
  -webkit-backdrop-filter: saturate(160%) blur(20px);
  display: flex;
  flex-direction: column;
  padding: max(18px, env(safe-area-inset-top)) max(18px, env(safe-area-inset-right))
    max(18px, env(safe-area-inset-bottom)) max(18px, env(safe-area-inset-left));
  gap: 14px;
}

.pf-lb-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.82);
  backdrop-filter: blur(20px) saturate(180%);
  -webkit-backdrop-filter: blur(20px) saturate(180%);
  border: 1px solid rgba(0, 0, 0, 0.1);
  box-shadow:
    0 10px 30px rgba(0, 0, 0, 0.18),
    inset 0 1px 0 rgba(255, 255, 255, 0.75);
  flex-wrap: wrap;
}

[data-theme="dark"] .pf-lb-bar {
  background: rgba(28, 28, 32, 0.76);
  border-color: rgba(255, 255, 255, 0.14);
  box-shadow:
    0 12px 34px rgba(0, 0, 0, 0.48),
    inset 0 1px 0 rgba(255, 255, 255, 0.14),
    inset 0 -1px 0 rgba(0, 0, 0, 0.25);
}

.pf-lb-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 34vw;
}

.pf-lb-tools {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.pf-lb-zoom-readout {
  min-width: 46px;
  text-align: center;
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--text-secondary);
}

.pf-lb-viewport {
  flex: 1;
  min-height: 0;
  border-radius: 18px;
  border: 1px solid rgba(255, 255, 255, 0.12);
  background: rgba(16, 16, 20, 0.62);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  position: relative;
  user-select: none;
}

.pf-lb-viewport.pannable {
  cursor: grab;
}

.pf-lb-viewport.panning {
  cursor: grabbing;
}

.pf-lb-canvas {
  width: min(92vw, 1280px);
  aspect-ratio: 16 / 9;
  border-radius: 14px;
  overflow: hidden;
  box-shadow: var(--shadow-lg);
  transform-origin: center center;
  transition: transform 0.12s ease-out;
}

.pf-lb-canvas.dragging {
  transition: none;
}

.pf-lb-canvas.style-paper-figure {
  background: #ffffff;
}

.pf-lb-canvas.style-sketchnote {
  background: #fffdf7;
}

.pf-lb-canvas.style-paper-figure.adapt-dark {
  background: #141417;
}

.pf-lb-canvas.style-sketchnote.adapt-dark {
  background: #191815;
}

.pf-lb-canvas svg {
  width: 100%;
  height: 100%;
  display: block;
}

@media (prefers-reduced-transparency: reduce) {
  .pf-lb-backdrop {
    background: rgba(12, 12, 14, 0.96);
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
  .pf-lb-bar {
    background: var(--bg-surface);
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
  .pf-diag-zoom-hint {
    background: #18181b;
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
  .pf-diag-overlay-busy {
    background: var(--bg-surface);
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .pf-diag-skeleton.loading::after {
    animation: none;
  }
  .pf-diag-zoom-hint,
  .pf-lb-canvas,
  .pf-diag-theme-toggle,
  .pf-diag-btn-primary {
    transition: none;
  }
}
`;

function injectStylesOnce(): void {
  if (typeof document === "undefined") return;
  const existing = document.getElementById(STYLE_ELEMENT_ID);
  if (existing) {
    if (existing.textContent !== DIAGRAM_CARD_CSS) {
      existing.textContent = DIAGRAM_CARD_CSS;
    }
    return;
  }
  const el = document.createElement("style");
  el.id = STYLE_ELEMENT_ID;
  el.textContent = DIAGRAM_CARD_CSS;
  document.head.appendChild(el);
}

// ============================================================================
// Bulletproof Deterministic SVG Dark-Mode Color Transformer
// ============================================================================

interface RGBA {
  r: number; // 0..255
  g: number; // 0..255
  b: number; // 0..255
  a: number; // 0..1
}

interface HSL {
  h: number; // 0..360
  s: number; // 0..1
  l: number; // 0..1
}

type ColorRole =
  | "canvas"
  | "panel"
  | "node"
  | "shape"
  | "text"
  | "marker"
  | "stroke"
  | "stop";

const NAMED_COLORS: Record<string, string> = {
  white: "#ffffff",
  black: "#000000",
  gray: "#808080",
  grey: "#808080",
  silver: "#c0c0c0",
  darkgray: "#a9a9a9",
  darkgrey: "#a9a9a9",
  lightgray: "#d3d3d3",
  lightgrey: "#d3d3d3",
  dimgray: "#696969",
  dimgrey: "#696969",
  gainsboro: "#dcdcdc",
  whitesmoke: "#f5f5f5",
  snow: "#fffafa",
  ivory: "#fffff0",
  floralwhite: "#fffaf0",
  ghostwhite: "#f8f8ff",
  aliceblue: "#f0f8ff",
  mintcream: "#f5fffa",
  azure: "#f0ffff",
  honeydew: "#f0fff0",
  lavender: "#e6e6fa",
  lavenderblush: "#fff0f5",
  linen: "#faf0e6",
  oldlace: "#fdf5e6",
  seashell: "#fff5ee",
  beige: "#f5f5dc",
  cornsilk: "#fff8dc",
  lightyellow: "#ffffe0",
  lemonchiffon: "#fffacd",
  papayawhip: "#ffefd5",
  mistyrose: "#ffe4e1",
  slategray: "#708090",
  slategrey: "#708090",
  darkslategray: "#2f4f4f",
  darkslategrey: "#2f4f4f",
  lightslategray: "#778899",
  lightslategrey: "#778899",
  red: "#ff0000",
  crimson: "#dc143c",
  darkred: "#8b0000",
  firebrick: "#b22222",
  maroon: "#800000",
  coral: "#ff7f50",
  tomato: "#ff6347",
  orange: "#ffa500",
  darkorange: "#ff8c00",
  gold: "#ffd700",
  yellow: "#ffff00",
  green: "#008000",
  darkgreen: "#006400",
  forestgreen: "#228b22",
  seagreen: "#2e8b57",
  olive: "#808000",
  teal: "#008080",
  cyan: "#00ffff",
  darkcyan: "#008b8b",
  blue: "#0000ff",
  darkblue: "#00008b",
  mediumblue: "#0000cd",
  navy: "#000080",
  royalblue: "#4169e1",
  steelblue: "#4682b4",
  dodgerblue: "#1e90ff",
  deepskyblue: "#00bfff",
  skyblue: "#87ceeb",
  lightblue: "#add8e6",
  indigo: "#4b0082",
  purple: "#800080",
  rebeccapurple: "#663399",
  blueviolet: "#8a2be2",
  violet: "#ee82ee",
  magenta: "#ff00ff",
  deeppink: "#ff1493",
  pink: "#ffc0cb",
  brown: "#a52a2a",
  sienna: "#a0522d",
  saddlebrown: "#8b4513",
  tan: "#d2b48c",
};

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

function rgbToHsl(r255: number, g255: number, b255: number): HSL {
  const r = r255 / 255;
  const g = g255 / 255;
  const b = b255 / 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const l = (max + min) / 2;
  const d = max - min;
  if (d === 0) return { h: 0, s: 0, l };
  const s = d / (1 - Math.abs(2 * l - 1));
  let h = 0;
  if (max === r) h = ((g - b) / d) % 6;
  else if (max === g) h = (b - r) / d + 2;
  else h = (r - g) / d + 4;
  h *= 60;
  if (h < 0) h += 360;
  return { h, s, l };
}

function hslToRgb(h: number, s: number, l: number): [number, number, number] {
  const hue = ((h % 360) + 360) % 360;
  const sat = clamp(s, 0, 1);
  const lig = clamp(l, 0, 1);
  const c = (1 - Math.abs(2 * lig - 1)) * sat;
  const x = c * (1 - Math.abs(((hue / 60) % 2) - 1));
  const m = lig - c / 2;
  let r1 = 0;
  let g1 = 0;
  let b1 = 0;
  if (hue < 60) [r1, g1, b1] = [c, x, 0];
  else if (hue < 120) [r1, g1, b1] = [x, c, 0];
  else if (hue < 180) [r1, g1, b1] = [0, c, x];
  else if (hue < 240) [r1, g1, b1] = [0, x, c];
  else if (hue < 300) [r1, g1, b1] = [x, 0, c];
  else [r1, g1, b1] = [c, 0, x];
  return [
    Math.round((r1 + m) * 255),
    Math.round((g1 + m) * 255),
    Math.round((b1 + m) * 255),
  ];
}

function relativeLuminance(r255: number, g255: number, b255: number): number {
  const toLinear = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * toLinear(r255) + 0.7152 * toLinear(g255) + 0.0722 * toLinear(b255);
}

function formatColor(r: number, g: number, b: number, a = 1): string {
  const rr = clamp(Math.round(r), 0, 255);
  const gg = clamp(Math.round(g), 0, 255);
  const bb = clamp(Math.round(b), 0, 255);
  const hex =
    "#" +
    rr.toString(16).padStart(2, "0") +
    gg.toString(16).padStart(2, "0") +
    bb.toString(16).padStart(2, "0");
  if (a < 0.999) {
    return `rgba(${rr}, ${gg}, ${bb}, ${Number(clamp(a, 0, 1).toFixed(3))})`;
  }
  return hex.toUpperCase();
}

function parseColor(raw: string): RGBA | null {
  const s = raw.trim().toLowerCase();
  if (
    !s ||
    s === "none" ||
    s === "transparent" ||
    s === "currentcolor" ||
    s === "inherit" ||
    s.startsWith("url(") ||
    s.startsWith("var(")
  ) {
    return null;
  }

  const mapped = NAMED_COLORS[s] ?? s;

  // Hex: #RGB, #RGBA, #RRGGBB, #RRGGBBAA
  if (mapped.startsWith("#")) {
    const hex = mapped.slice(1);
    if (hex.length === 3 || hex.length === 4) {
      const r = parseInt(hex[0] + hex[0], 16);
      const g = parseInt(hex[1] + hex[1], 16);
      const b = parseInt(hex[2] + hex[2], 16);
      const a = hex.length === 4 ? parseInt(hex[3] + hex[3], 16) / 255 : 1;
      if (!Number.isNaN(r) && !Number.isNaN(g) && !Number.isNaN(b) && !Number.isNaN(a)) {
        return { r, g, b, a };
      }
    } else if (hex.length === 6 || hex.length === 8) {
      const r = parseInt(hex.slice(0, 2), 16);
      const g = parseInt(hex.slice(2, 4), 16);
      const b = parseInt(hex.slice(4, 6), 16);
      const a = hex.length === 8 ? parseInt(hex.slice(6, 8), 16) / 255 : 1;
      if (!Number.isNaN(r) && !Number.isNaN(g) && !Number.isNaN(b) && !Number.isNaN(a)) {
        return { r, g, b, a };
      }
    }
    return null;
  }

  // rgb() / rgba()
  const rgbMatch = mapped.match(
    /^rgba?\(\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)(?:\s*[,/]\s*([0-9.]+%?))?\s*\)$/
  );
  if (rgbMatch) {
    const parseChannel = (tok: string) =>
      tok.endsWith("%") ? (parseFloat(tok) / 100) * 255 : parseFloat(tok);
    const r = clamp(parseChannel(rgbMatch[1]), 0, 255);
    const g = clamp(parseChannel(rgbMatch[2]), 0, 255);
    const b = clamp(parseChannel(rgbMatch[3]), 0, 255);
    const aTok = rgbMatch[4];
    const a = aTok
      ? aTok.endsWith("%")
        ? clamp(parseFloat(aTok) / 100, 0, 1)
        : clamp(parseFloat(aTok), 0, 1)
      : 1;
    return { r, g, b, a };
  }

  // hsl() / hsla()
  const hslMatch = mapped.match(
    /^hsla?\(\s*([0-9.-]+)(?:deg)?\s*[,\s]\s*([0-9.]+)%\s*[,\s]\s*([0-9.]+)%(?:\s*[,/]\s*([0-9.]+%?))?\s*\)$/
  );
  if (hslMatch) {
    const h = parseFloat(hslMatch[1]);
    const sat = clamp(parseFloat(hslMatch[2]) / 100, 0, 1);
    const lig = clamp(parseFloat(hslMatch[3]) / 100, 0, 1);
    const [r, g, b] = hslToRgb(h, sat, lig);
    const aTok = hslMatch[4];
    const a = aTok
      ? aTok.endsWith("%")
        ? clamp(parseFloat(aTok) / 100, 0, 1)
        : clamp(parseFloat(aTok), 0, 1)
      : 1;
    return { r, g, b, a };
  }

  return null;
}

/**
 * Chroma-aware neutrality detector.
 * In pure HSL, Tailwind Slate (#F8FAFC, #F1F5F9, #E2E8F0, #0F172A, #1E293B) and warm whites
 * (#FFFDF7) report misleadingly high S_hsl because (1 - |2L - 1|) approaches 0.
 * Checking RGB chroma C = (max - min) / 255 cleanly separates neutrals from true chromatic colors.
 */
function isNeutralColor(rgba: RGBA, hsl: HSL): boolean {
  const chroma = (Math.max(rgba.r, rgba.g, rgba.b) - Math.min(rgba.r, rgba.g, rgba.b)) / 255;
  if (hsl.l >= 0.78) {
    return chroma < 0.038 || hsl.s < 0.45;
  }
  return chroma < 0.18 || hsl.s < 0.36;
}

function isWarmPaperColor(rgba: RGBA, hsl: HSL): boolean {
  const chroma = (Math.max(rgba.r, rgba.g, rgba.b) - Math.min(rgba.r, rgba.g, rgba.b)) / 255;
  if (hsl.l < 0.9 || hsl.h < 34 || hsl.h > 62 || rgba.r <= rgba.b + 4) {
    return false;
  }
  // Matches warm off-white (#FFFDF7) and warm cream paper (#FAF4E6), excluding saturated orange (#FFF7ED)
  return chroma < 0.04 || hsl.s < 0.75;
}

/**
 * Lift a chromatic text color on dark mode until its WCAG relative luminance clears `minRelLum`,
 * guaranteeing >= 4.5:1 contrast against every dark module box (whose luminance <= 0.045).
 */
function liftChromaticText(h: number, s: number, minRelLum = 0.4): [number, number, number] {
  const targetSat = clamp(s * 0.88, 0.58, 0.9);
  let l = h >= 42 && h <= 178 ? 0.66 : 0.75;
  let rgb = hslToRgb(h, targetSat, l);
  while (relativeLuminance(rgb[0], rgb[1], rgb[2]) < minRelLum && l < 0.88) {
    l = Math.min(0.88, l + 0.02);
    rgb = hslToRgb(h, targetSat, l);
  }
  return rgb;
}

/**
 * Ensure a solid dark/saturated badge fill keeps WCAG >= 4.5:1 contrast with white (#FFFFFF) text
 * on top (relLum <= 0.175 -> (1.05)/(0.225) = 4.67:1).
 */
function ensureWhiteTextBadgeContrast(
  h: number,
  s: number,
  initialL: number
): [number, number, number] {
  let l = clamp(initialL, 0.24, 0.44);
  const sat = clamp(s, 0.55, 0.95);
  let rgb = hslToRgb(h, sat, l);
  while (relativeLuminance(rgb[0], rgb[1], rgb[2]) > 0.172 && l > 0.18) {
    l = Math.max(0.18, l - 0.02);
    rgb = hslToRgb(h, sat, l);
  }
  return rgb;
}

function remapColorForDarkMode(raw: string, role: ColorRole): string | null {
  const rgba = parseColor(raw);
  if (!rgba) return null;

  const hsl = rgbToHsl(rgba.r, rgba.g, rgba.b);
  const neutral = isNeutralColor(rgba, hsl);
  const { h, s, l } = hsl;
  const a = rgba.a;

  // 1. Canvas background (`.pf-svg-bg` or full-bleed first <rect>)
  if (role === "canvas") {
    if (isWarmPaperColor(rgba, hsl)) {
      return formatColor(25, 24, 21, a); // #191815 warm charcoal inkboard
    }
    if (neutral || l >= 0.78) {
      return formatColor(20, 20, 23, a); // #141417 Apple dark canvas
    }
    const [r, g, b] = hslToRgb(h, clamp(s * 0.35, 0.12, 0.28), 0.11);
    return formatColor(r, g, b, a);
  }

  // 2. Text & tspan ink
  if (role === "text") {
    // Preserve white/very light text (e.g., numbers inside solid accent badges)
    if (l >= 0.82) {
      return formatColor(255, 255, 255, a);
    }
    if (neutral) {
      if (l <= 0.2) return formatColor(245, 245, 247, a); // #F5F5F7 primary ink
      if (l <= 0.35) return formatColor(226, 229, 236, a); // #E2E5EC secondary ink
      if (l <= 0.54) return formatColor(184, 189, 201, a); // #B8BDC9 muted ink
      return formatColor(156, 163, 178, a); // #9CA3B2 light caption ink
    }
    // Chromatic text (e.g., #0071E3, #059669, #6D28D9, #991B1B) -> luminous Apple dark accent
    if (l < 0.7) {
      const [r, g, b] = liftChromaticText(h, s, 0.4);
      return formatColor(r, g, b, a);
    }
    return formatColor(rgba.r, rgba.g, rgba.b, a);
  }

  // 3. Arrowheads (<marker> children) & small connector dots
  if (role === "marker") {
    if (neutral) {
      if (l <= 0.35) return formatColor(199, 204, 214, a); // #C7CCD6 primary arrow head
      if (l <= 0.62) return formatColor(152, 160, 176, a); // #98A0B0 auxiliary arrow head
      return formatColor(122, 130, 146, a);
    }
    const [r, g, b] = hslToRgb(h, clamp(s, 0.55, 0.92), clamp(Math.max(l, 0.64), 0.64, 0.78));
    return formatColor(r, g, b, a);
  }

  // 4. Strokes (arrows, dividers, panel/card/module borders)
  if (role === "stroke") {
    if (neutral) {
      if (l <= 0.35) return formatColor(199, 204, 214, a); // #C7CCD6 dark arrows -> bright silver-slate
      if (l <= 0.58) return formatColor(152, 160, 176, a); // #98A0B0 auxiliary dashed arrows
      if (l < 0.78) return formatColor(74, 77, 90, a); // #4A4D5A card borders (#94A3B8)
      return formatColor(58, 58, 68, a); // #3A3A44 subtle panel/frame hairline (#CBD5E1/#E2E8F0)
    }
    if (l >= 0.65) {
      // Light pastel borders (#BFDBFE, #93C5FD, #A7F3D0, #DDD6FE, #C4B5FD, #FCA5A5)
      const borderL = h >= 215 && h <= 285 ? 0.56 : 0.46;
      const [r, g, b] = hslToRgb(h, clamp(s * 0.7, 0.42, 0.68), borderL);
      return formatColor(r, g, b, a);
    }
    // Saturated accent strokes (#0071E3, #059669, #6D28D9)
    const [r, g, b] = hslToRgb(h, clamp(s, 0.55, 0.9), clamp(Math.max(l, 0.62), 0.62, 0.74));
    return formatColor(r, g, b, a);
  }

  // 5. Surfaces / Shapes / Panels / Nodes / Gradient stops
  // Warm cream sketchnote panels (#FAF4E6, #FFFDF7)
  if (isWarmPaperColor(rgba, hsl) && role !== "node") {
    return formatColor(34, 32, 27, a); // #22201B warm charcoal panel
  }

  if (neutral) {
    if (l >= 0.78) {
      if (role === "panel") {
        return formatColor(27, 27, 32, a); // #1B1B20 elevated zone panel
      }
      if (role === "node") {
        return formatColor(34, 34, 42, a); // #22222A elevated inner card
      }
      // Unclassed neutral light surface (aligned to Tailwind Slate #FFFFFF / #F8FAFC / #F1F5F9 / #E2E8F0)
      if (l >= 0.99) return formatColor(34, 34, 42, a); // #22222A inner white card
      if (l >= 0.97) return formatColor(27, 27, 32, a); // #1B1B20 #F8FAFC zone
      if (l >= 0.93) return formatColor(36, 36, 45, a); // #24242D #F1F5F9 sub-card
      return formatColor(45, 45, 55, a); // #2D2D37 #E2E8F0 chip/tag
    }
    if (l >= 0.55) {
      return formatColor(50, 50, 61, a); // #32323D mid-light neutral shape
    }
    // Dark neutral badge/header bar (#0F172A, #1E293B, #334155) keeping white text legible
    return formatColor(46, 50, 63, a); // #2E323F elevated graphite badge (>12:1 w/ #FFFFFF)
  }

  // Chromatic surfaces:
  if (l >= 0.78) {
    // Light pastel module fills (#EFF6FF, #ECFDF5, #F5F3FF, #FEF2F2, #FEF3C7, #FFF7ED, #DBEAFE)
    // Keep yellow/green/emerald hues slightly lower L so perceptual luminance stays <= 0.042
    const isBrightHue = h >= 38 && h <= 178;
    const baseL = isBrightHue ? 0.16 : 0.185;
    const targetL = clamp(baseL + (1 - l) * 0.16, isBrightHue ? 0.15 : 0.175, isBrightHue ? 0.185 : 0.22);
    const targetS = clamp(s * 0.46, 0.28, 0.45);
    const [r, g, b] = hslToRgb(h, targetS, targetL);
    return formatColor(r, g, b, a);
  }

  if (l >= 0.55) {
    // Mid-light decorative fills (e.g., #FEF08A highlighter, #93C5FD, #A7F3D0)
    // Cap perceptual luminance <= 0.042 so dark-mode text remains >= 4.5:1 readable on top
    const isBrightHue = h >= 38 && h <= 178;
    const targetL = isBrightHue ? 0.165 : 0.24;
    const targetS = clamp(s * 0.52, 0.3, 0.5);
    const [r, g, b] = hslToRgb(h, targetS, targetL);
    return formatColor(r, g, b, a);
  }

  // Solid dark/saturated pill/badge fills (#0071E3, #059669, #6D28D9, #1D4ED8, #E11D48, #991B1B)
  // Maintain crisp >= 4.5:1 contrast for white text sitting on top
  const [r, g, b] = ensureWhiteTextBadgeContrast(h, s, Math.max(l, 0.36));
  return formatColor(r, g, b, a);
}

function parseViewBoxDims(root: Element): { w: number; h: number } {
  const vb = (root.getAttribute("viewBox") || "").trim().split(/[\s,]+/).map(Number);
  if (vb.length === 4 && vb[2] > 0 && vb[3] > 0) {
    return { w: vb[2], h: vb[3] };
  }
  const w = parseFloat(root.getAttribute("width") || "960") || 960;
  const h = parseFloat(root.getAttribute("height") || "540") || 540;
  return { w, h };
}

function isFullBleedBackgroundRect(el: Element, vbW: number, vbH: number): boolean {
  if (el.tagName.toLowerCase() !== "rect") return false;
  const cls = el.getAttribute("class") || "";
  if (/\bpf-svg-bg\b/.test(cls)) return true;
  const wAttr = (el.getAttribute("width") || "").trim();
  const hAttr = (el.getAttribute("height") || "").trim();
  const wRatio = wAttr.endsWith("%") ? parseFloat(wAttr) / 100 : parseFloat(wAttr) / vbW;
  const hRatio = hAttr.endsWith("%") ? parseFloat(hAttr) / 100 : parseFloat(hAttr) / vbH;
  return wRatio >= 0.9 && hRatio >= 0.9;
}

function isSmallPolygonArrowhead(el: Element): boolean {
  const pts = (el.getAttribute("points") || "")
    .trim()
    .split(/[\s,]+/)
    .map(Number)
    .filter((n) => !Number.isNaN(n));
  if (pts.length !== 6) return false;
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  for (let i = 0; i + 1 < pts.length; i += 2) {
    minX = Math.min(minX, pts[i]);
    maxX = Math.max(maxX, pts[i]);
    minY = Math.min(minY, pts[i + 1]);
    maxY = Math.max(maxY, pts[i + 1]);
  }
  return maxX - minX <= 28 && maxY - minY <= 28;
}

function isInsideTag(el: Element, tagName: string): boolean {
  let cur: Element | null = el.parentElement;
  while (cur) {
    if (cur.tagName.toLowerCase() === tagName) return true;
    cur = cur.parentElement;
  }
  return false;
}

function inferElementFillRole(
  el: Element,
  isCanvasRect: boolean
): ColorRole {
  const tag = el.tagName.toLowerCase();
  const cls = el.getAttribute("class") || "";

  if (tag === "text" || tag === "tspan" || tag === "textpath") {
    return "text";
  }
  if (tag === "stop") {
    return "stop";
  }
  if (isInsideTag(el, "marker") || /\bpf-svg-marker\b/.test(cls)) {
    return "marker";
  }
  if (isCanvasRect) {
    return "canvas";
  }
  if (/\bpf-svg-text\b|\bpf-svg-subtext\b|\bpf-svg-muted\b/.test(cls)) {
    return "text";
  }
  if (/\bpf-svg-panel\b/.test(cls)) {
    return "panel";
  }
  if (/\bpf-svg-node\b/.test(cls)) {
    return "node";
  }
  if (tag === "circle") {
    const r = parseFloat(el.getAttribute("r") || "0");
    if (r > 0 && r <= 5) return "marker";
  }
  if (tag === "polygon" && isSmallPolygonArrowhead(el)) {
    return "marker";
  }
  if (tag === "g") {
    const hasText = Boolean(el.querySelector("text, tspan"));
    const hasShapes = Boolean(el.querySelector("rect, circle, ellipse, polygon, path"));
    if (hasText && !hasShapes) return "text";
  }
  return "shape";
}

function inferCssSelectorFillRole(selector: string): ColorRole {
  const s = selector.toLowerCase();
  if (/\b(text|tspan|textpath)\b|\.pf-svg-(text|subtext|muted)\b|\.(title|subtitle|label|caption|heading|note-text)\b/.test(s)) {
    return "text";
  }
  if (/\bmarker\b|\.pf-svg-marker\b|arrow/.test(s)) {
    return "marker";
  }
  if (/\.pf-svg-bg\b/.test(s)) {
    return "canvas";
  }
  if (/\.pf-svg-panel\b/.test(s)) {
    return "panel";
  }
  if (/\.pf-svg-node\b/.test(s)) {
    return "node";
  }
  return "shape";
}

function transformCssDeclarations(decls: string, fillRole: ColorRole): string {
  return decls.replace(
    /(^|[;\s])((?:fill|stroke|stop-color|color)\s*:\s*)([^;!}]+)(\s*!important)?/gi,
    (full, lead: string, prefix: string, value: string, imp?: string) => {
      const prop = prefix.split(":")[0].trim().toLowerCase();
      const role: ColorRole =
        prop === "stroke"
          ? "stroke"
          : prop === "stop-color"
          ? "stop"
          : prop === "color"
          ? "text"
          : fillRole;
      const remapped = remapColorForDarkMode(value, role);
      return remapped ? `${lead}${prefix}${remapped}${imp || ""}` : full;
    }
  );
}

function transformSvgStyleSheet(cssText: string): string {
  // Strip comments safely then transform each selector { declarations } block
  return cssText.replace(
    /([^{}@]+)\{([^{}]+)\}/g,
    (match, selector: string, body: string) => {
      const fillRole = inferCssSelectorFillRole(selector);
      const nextBody = transformCssDeclarations(body, fillRole);
      return nextBody === body ? match : `${selector}{${nextBody}}`;
    }
  );
}

function hasExplicitFill(el: Element): boolean {
  const attrFill = el.getAttribute("fill");
  if (attrFill && attrFill.trim()) return true;
  const styleAttr = el.getAttribute("style") || "";
  if (/(?:^|;)\s*fill\s*:/i.test(styleAttr)) return true;
  return false;
}

function hasInheritedFill(el: Element): boolean {
  let cur: Element | null = el;
  while (cur) {
    if (hasExplicitFill(cur)) return true;
    cur = cur.parentElement;
  }
  return false;
}

/**
 * Deterministically transforms any light-mode PaperFlow SVG (semantic classes, inline hex/rgb/named
 * attributes, inline styles, and embedded `<style>` sheets) into an Apple Dark Mode SVG with
 * preserved hue semantics and WCAG AA (>= 4.5:1) text-on-card legibility.
 */
export function adaptSvgForDarkMode(svg: string): string {
  if (!svg || !svg.includes("<svg")) return svg;
  if (typeof DOMParser === "undefined" || typeof XMLSerializer === "undefined") {
    return svg;
  }

  try {
    const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
    if (doc.querySelector("parsererror")) return svg;
    const root = doc.documentElement;
    if (!root || root.tagName.toLowerCase() !== "svg") return svg;

    const { w: vbW, h: vbH } = parseViewBoxDims(root);
    let canvasFound = false;

    // Track CSS classes that declare fill inside <style> so we don't overwrite them with fallback ink
    const styleFillSelectors: string[] = [];
    const styleNodes = Array.from(root.querySelectorAll("style"));
    for (const styleEl of styleNodes) {
      if (!styleEl.textContent) continue;
      const fillBlockRe = /([^{}@]+)\{([^{}]+)\}/g;
      let m: RegExpExecArray | null;
      while ((m = fillBlockRe.exec(styleEl.textContent)) !== null) {
        if (/(?:^|;|\s)fill\s*:/i.test(m[2])) {
          styleFillSelectors.push(m[1]);
        }
      }
      styleEl.textContent = transformSvgStyleSheet(styleEl.textContent);
    }

    const combinedStyleSelectors = styleFillSelectors.join(" ");
    const allElements = [root, ...Array.from(root.querySelectorAll("*"))];

    for (const el of allElements) {
      const tag = el.tagName.toLowerCase();
      if (tag === "style" || tag === "title" || tag === "desc") continue;

      const isCanvas =
        !canvasFound && isFullBleedBackgroundRect(el, vbW, vbH);
      if (isCanvas) canvasFound = true;

      const fillRole = inferElementFillRole(el, isCanvas);

      // Transform fill attribute
      const fillAttr = el.getAttribute("fill");
      if (fillAttr !== null) {
        const nextFill = remapColorForDarkMode(fillAttr, fillRole);
        if (nextFill) el.setAttribute("fill", nextFill);
      } else if (tag === "text" && !hasInheritedFill(el)) {
        // Guard against implicit default black SVG text when neither attributes nor <style> set fill
        const clsList = (el.getAttribute("class") || "").split(/\s+/).filter(Boolean);
        const styledByCss =
          /\btext\b/i.test(combinedStyleSelectors) ||
          clsList.some((c) => combinedStyleSelectors.includes(`.${c}`));
        if (!styledByCss) {
          const fallbackInk = clsList.includes("pf-svg-muted")
            ? "#B8BDC9"
            : clsList.includes("pf-svg-subtext")
            ? "#E2E5EC"
            : "#F5F5F7";
          el.setAttribute("fill", fallbackInk);
        }
      } else if (
        isInsideTag(el, "marker") &&
        (tag === "path" || tag === "polygon" || tag === "circle") &&
        !hasExplicitFill(el)
      ) {
        el.setAttribute("fill", "#C7CCD6");
      }

      // Transform stroke attribute
      const strokeAttr = el.getAttribute("stroke");
      if (strokeAttr !== null) {
        const nextStroke = remapColorForDarkMode(strokeAttr, "stroke");
        if (nextStroke) el.setAttribute("stroke", nextStroke);
      }

      // Transform stop-color on gradient stops
      const stopAttr = el.getAttribute("stop-color");
      if (stopAttr !== null) {
        const nextStop = remapColorForDarkMode(stopAttr, "stop");
        if (nextStop) el.setAttribute("stop-color", nextStop);
      }

      // Transform inline style="..."
      const styleAttr = el.getAttribute("style");
      if (styleAttr) {
        const nextStyle = transformCssDeclarations(styleAttr, fillRole);
        if (nextStyle !== styleAttr) el.setAttribute("style", nextStyle);
      }
    }

    root.setAttribute("data-paperflow-theme", "dark");
    return new XMLSerializer().serializeToString(root);
  } catch {
    return svg;
  }
}

/**
 * Defense-in-depth client-side SVG sanitizer + optional `<defs>` ID suffixer
 * (prevents marker ID collisions when card + fullscreen lightbox mount simultaneously).
 */
function prepareSafeSvg(rawSvg: string | null | undefined, idSuffix = ""): string {
  if (!rawSvg) return "";
  const trimmed = rawSvg.trim();
  if (!trimmed.toLowerCase().includes("<svg")) return "";

  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(trimmed, "image/svg+xml");
    if (doc.querySelector("parsererror")) {
      return "";
    }
    const root = doc.documentElement;
    if (!root || root.tagName.toLowerCase() !== "svg") {
      return "";
    }

    const forbidden = ["script", "foreignobject", "iframe", "object", "embed", "image"];
    forbidden.forEach((tag) => {
      root.querySelectorAll(tag).forEach((node) => node.remove());
    });

    const idMap = new Map<string, string>();
    const allElements = [root, ...Array.from(root.querySelectorAll("*"))];

    for (const el of allElements) {
      for (const attr of Array.from(el.attributes)) {
        const name = attr.name.toLowerCase();
        const val = attr.value.trim();
        if (name.startsWith("on")) {
          el.removeAttribute(attr.name);
        } else if ((name === "href" || name === "xlink:href" || name === "src") && !val.startsWith("#")) {
          el.removeAttribute(attr.name);
        } else if (/javascript:|vbscript:/i.test(val)) {
          el.removeAttribute(attr.name);
        }
      }
      if (idSuffix && el.hasAttribute("id")) {
        const oldId = el.getAttribute("id") || "";
        if (oldId) {
          const nextId = `${oldId}${idSuffix}`;
          idMap.set(oldId, nextId);
          el.setAttribute("id", nextId);
        }
      }
    }

    if (idSuffix && idMap.size > 0) {
      const urlRefRe = /url\(\s*['"]?#([^)'"]+)['"]?\s*\)/g;
      for (const el of allElements) {
        for (const attr of Array.from(el.attributes)) {
          const val = attr.value;
          if ((attr.name === "href" || attr.name === "xlink:href") && val.startsWith("#")) {
            const target = val.slice(1);
            if (idMap.has(target)) {
              el.setAttribute(attr.name, `#${idMap.get(target)}`);
            }
          } else if (val.includes("url(") && val.includes("#")) {
            const replaced = val.replace(urlRefRe, (_m, ref: string) =>
              idMap.has(ref) ? `url(#${idMap.get(ref)})` : `url(#${ref})`
            );
            el.setAttribute(attr.name, replaced);
          }
        }
        if (el.tagName.toLowerCase() === "style" && el.textContent && el.textContent.includes("#")) {
          el.textContent = el.textContent.replace(urlRefRe, (_m, ref: string) =>
            idMap.has(ref) ? `url(#${idMap.get(ref)})` : `url(#${ref})`
          );
        }
      }
    }

    return new XMLSerializer().serializeToString(root);
  } catch {
    return "";
  }
}

function makeDownloadFilename(itemId: string, title: string, style: DiagramStyle): string {
  const base = (itemId || title || "paper")
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
  return `${base || "paper"}_${style}.svg`;
}

export const DiagramCard: React.FC<DiagramCardProps> = ({
  itemId,
  title,
  svg,
  style = "paper-figure",
  status = "none",
  updatedAt,
  theme = "light",
  aiName = "AI",
  onGenerate,
  className = "",
}) => {
  const [activeStyle, setActiveStyle] = useState<DiagramStyle>(style);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [downloaded, setDownloaded] = useState(false);
  const [adaptDarkCanvas, setAdaptDarkCanvas] = useState(true);

  // Lightbox zoom & pan state
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const dragOriginRef = useRef<{ mx: number; my: number; px: number; py: number } | null>(null);
  const viewportRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    injectStylesOnce();
  }, []);

  useEffect(() => {
    setActiveStyle(style);
    setErrorMsg(null);
  }, [itemId, style]);

  const effectiveAdaptDark = theme === "dark" && adaptDarkCanvas;

  // Original sanitized light-mode SVG (used for light mode & standalone publication SVG download)
  const safeInlineSvg = useMemo(() => prepareSafeSvg(svg, ""), [svg]);

  // Display-ready inline SVG (deterministically adapted for Dark Mode when active)
  const displayInlineSvg = useMemo(
    () => (effectiveAdaptDark && safeInlineSvg ? adaptSvgForDarkMode(safeInlineSvg) : safeInlineSvg),
    [safeInlineSvg, effectiveAdaptDark]
  );

  // Display-ready fullscreen QuickLook lightbox SVG (namespaced IDs + dark-mode adaptation)
  const displayLightboxSvg = useMemo(() => {
    if (!lightboxOpen) return "";
    const safe = prepareSafeSvg(svg, "_lb");
    if (!safe) return "";
    return effectiveAdaptDark ? adaptSvgForDarkMode(safe) : safe;
  }, [svg, lightboxOpen, effectiveAdaptDark]);

  const isLoading = busy || status === "pending";

  const triggerGenerate = async (targetStyle: DiagramStyle, force: boolean) => {
    if (busy) return;
    const prevStyle = activeStyle;
    setActiveStyle(targetStyle);
    setBusy(true);
    setErrorMsg(null);
    try {
      await onGenerate(targetStyle, { force });
    } catch (err) {
      if (safeInlineSvg) setActiveStyle(prevStyle);
      setErrorMsg((err as Error)?.message || "图解生成失败，请稍后重试。");
    } finally {
      setBusy(false);
    }
  };

  const handleStyleSwitch = (next: DiagramStyle) => {
    if (next === activeStyle && safeInlineSvg) return;
    void triggerGenerate(next, false);
  };

  const handleDownload = () => {
    if (!safeInlineSvg) return;
    const standalone = safeInlineSvg.startsWith("<?xml")
      ? safeInlineSvg
      : `<?xml version="1.0" encoding="UTF-8"?>\n${safeInlineSvg}`;
    const blob = new Blob([standalone], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = makeDownloadFilename(itemId, title, activeStyle);
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    setDownloaded(true);
    window.setTimeout(() => setDownloaded(false), 1800);
  };

  const resetZoom = () => {
    setZoom(1);
    setPan({ x: 0, y: 0 });
  };

  const adjustZoom = (delta: number) => {
    setZoom((prev) => {
      const next = Math.min(3, Math.max(0.5, Number((prev + delta).toFixed(2))));
      if (next <= 1) setPan({ x: 0, y: 0 });
      return next;
    });
  };

  // Keyboard shortcuts when lightbox is open
  useEffect(() => {
    if (!lightboxOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setLightboxOpen(false);
      } else if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        adjustZoom(0.25);
      } else if (e.key === "-") {
        e.preventDefault();
        adjustZoom(-0.25);
      } else if (e.key === "0") {
        e.preventDefault();
        resetZoom();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [lightboxOpen]);

  const openLightbox = () => {
    if (!safeInlineSvg) return;
    resetZoom();
    setLightboxOpen(true);
  };

  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (zoom <= 1) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    setDragging(true);
    dragOriginRef.current = { mx: e.clientX, my: e.clientY, px: pan.x, py: pan.y };
  };

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!dragging || !dragOriginRef.current) return;
    const dx = e.clientX - dragOriginRef.current.mx;
    const dy = e.clientY - dragOriginRef.current.my;
    setPan({ x: dragOriginRef.current.px + dx, y: dragOriginRef.current.py + dy });
  };

  const onPointerUp = () => {
    setDragging(false);
    dragOriginRef.current = null;
  };

  // Non-passive wheel listener for smooth macOS trackpad pinch-to-zoom inside lightbox
  useEffect(() => {
    if (!lightboxOpen) return;
    const el = viewportRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      adjustZoom(e.deltaY < 0 ? 0.2 : -0.2);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [lightboxOpen]);

  const styleSwitcher = (
    <div className="pf-segmented compact pf-diag-style-seg" role="tablist" aria-label="图解风格">
      <button
        type="button"
        role="tab"
        aria-selected={activeStyle === "paper-figure"}
        className={activeStyle === "paper-figure" ? "active" : ""}
        disabled={isLoading}
        onClick={() => handleStyleSwitch("paper-figure")}
        title="学术顶会矢量框架图风 (paper-figure)"
      >
        <Layers size={12} />
        <span>学术框架</span>
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={activeStyle === "sketchnote"}
        className={activeStyle === "sketchnote" ? "active" : ""}
        disabled={isLoading}
        onClick={() => handleStyleSwitch("sketchnote")}
        title="温暖科研手绘笔记风 (sketchnote)"
      >
        <PenTool size={12} />
        <span>笔记手绘</span>
      </button>
    </div>
  );

  const darkCanvasToggle =
    theme === "dark" && safeInlineSvg ? (
      <button
        type="button"
        className={`pf-diag-theme-toggle ${adaptDarkCanvas ? "active" : ""}`}
        onClick={() => setAdaptDarkCanvas((v) => !v)}
        aria-pressed={adaptDarkCanvas}
        title={adaptDarkCanvas ? "当前：深色适配，点击切换原纸面" : "当前：原纸面，点击切换深色适配"}
      >
        {adaptDarkCanvas ? <Moon size={12} /> : <Sun size={12} />}
        <span>{adaptDarkCanvas ? "深色适配" : "原纸面"}</span>
      </button>
    ) : null;

  return (
    <>
      <section className={`pf-diag-sheet ${className}`.trim()}>
        <div className="pf-diag-head">
          <div className="pf-diag-title-group">
            <h2>方法架构图解</h2>
            <span className="pf-diag-tag">paper-craft</span>
          </div>

          <div className="pf-diag-controls">
            {styleSwitcher}
            {darkCanvasToggle}

            <button
              type="button"
              className="pf-icon-btn"
              onClick={() => triggerGenerate(activeStyle, true)}
              disabled={isLoading}
              aria-label="重新生成当前风格图解"
              title={`调用 ${aiName} 重新生成当前风格图解`}
            >
              <RefreshCw size={14} className={isLoading ? "spin" : ""} />
            </button>

            <button
              type="button"
              className="pf-icon-btn"
              onClick={handleDownload}
              disabled={!safeInlineSvg || isLoading}
              aria-label="下载独立矢量 SVG 文件"
              title="下载独立矢量 SVG 文件"
            >
              {downloaded ? <Check size={14} color="#16a34a" /> : <Download size={14} />}
            </button>

            <button
              type="button"
              className="pf-icon-btn"
              onClick={openLightbox}
              disabled={!safeInlineSvg}
              aria-label="全屏缩放预览"
              title="全屏缩放预览"
            >
              <Maximize2 size={14} />
            </button>
          </div>
        </div>

        {errorMsg && (
          <div className="pf-diag-error" role="alert">
            <div className="pf-diag-error-left">
              <AlertCircle size={14} />
              <span>{errorMsg}</span>
            </div>
            <button
              type="button"
              className="pf-pill-btn"
              onClick={() => triggerGenerate(activeStyle, true)}
              disabled={isLoading}
            >
              重试
            </button>
          </div>
        )}

        {displayInlineSvg ? (
          <div
            className={`pf-diag-stage style-${activeStyle} ${effectiveAdaptDark ? "adapt-dark" : ""}`}
            onClick={openLightbox}
            role="button"
            tabIndex={0}
            aria-label="放大查看方法架构图解"
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                openLightbox();
              }
            }}
          >
            <div
              className="pf-diag-svg-wrap"
              dangerouslySetInnerHTML={{ __html: displayInlineSvg }}
            />
            <span className="pf-diag-zoom-hint">
              <Maximize2 size={11} />
              <span>点击放大查看</span>
            </span>

            {isLoading && (
              <div className="pf-diag-overlay-busy" onClick={(e) => e.stopPropagation()}>
                <RefreshCw size={18} className="spin" />
                <span>
                  {aiName} 正在按 {activeStyle === "paper-figure" ? "学术框架" : "笔记手绘"} 规范绘制矢量图解...
                </span>
              </div>
            )}
          </div>
        ) : (
          <div className={`pf-diag-skeleton ${isLoading ? "loading" : ""}`}>
            {isLoading ? (
              <>
                <RefreshCw size={20} className="spin" />
                <p className="pf-diag-empty-title">正在生成 16:9 方法架构图解...</p>
                <p className="pf-diag-empty-sub">
                  基于 <code>paper-craft-skills</code> ({activeStyle}) 提取「输入 → 核心机制 → 关键结果」矢量结构。
                </p>
              </>
            ) : (
              <>
                <Sparkles size={20} style={{ color: "var(--accent)" }} />
                <p className="pf-diag-empty-title">
                  {status === "failed" ? "上次图解生成未成功" : "尚未生成方法架构图解"}
                </p>
                <p className="pf-diag-empty-sub">
                  一键调用 {aiName} 按 <code>paper-craft-skills</code> 规范绘制 16:9 清晰矢量图解，支持随时切换学术框架风与手绘笔记风。
                </p>
                <div className="pf-diag-empty-actions">
                  <button
                    type="button"
                    className="pf-diag-btn-primary"
                    onClick={() => triggerGenerate("paper-figure", true)}
                  >
                    <Layers size={13} />
                    <span>生成学术框架图</span>
                  </button>
                  <button
                    type="button"
                    className="pf-pill-btn"
                    onClick={() => triggerGenerate("sketchnote", true)}
                  >
                    <PenTool size={13} />
                    <span>生成笔记手绘图</span>
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {displayInlineSvg && (
          <div className="pf-diag-footer">
            <span>
              {activeStyle === "paper-figure" ? "Publication Paper Figure · 16:9 SVG" : "Warm Study Sketchnote · 16:9 SVG"}
              {updatedAt ? ` · 更新于 ${updatedAt.slice(0, 16).replace("T", " ")}` : ""}
            </span>
          </div>
        )}
      </section>

      {/* macOS QuickLook-style Fullscreen Vector Lightbox */}
      {lightboxOpen && displayLightboxSvg && (
        <div
          className="pf-lb-backdrop"
          onClick={() => setLightboxOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label={`${title} 方法架构图解`}
        >
          <div className="pf-lb-bar" onClick={(e) => e.stopPropagation()}>
            <span className="pf-lb-title" title={title}>
              {title}
            </span>

            <div className="pf-lb-tools">
              {styleSwitcher}
              {darkCanvasToggle}

              <span className="pf-bar-sep" />

              <button
                type="button"
                className="pf-icon-btn"
                onClick={() => adjustZoom(-0.25)}
                disabled={zoom <= 0.5}
                aria-label="缩小图解"
                title="缩小 (-)"
              >
                <ZoomOut size={15} />
              </button>
              <span className="pf-lb-zoom-readout">{Math.round(zoom * 100)}%</span>
              <button
                type="button"
                className="pf-icon-btn"
                onClick={() => adjustZoom(0.25)}
                disabled={zoom >= 3}
                aria-label="放大图解"
                title="放大 (+)"
              >
                <ZoomIn size={15} />
              </button>
              <button
                type="button"
                className="pf-icon-btn"
                onClick={resetZoom}
                aria-label="重置缩放"
                title="重置缩放 (0)"
              >
                <RotateCcw size={14} />
              </button>

              <span className="pf-bar-sep" />

              <button
                type="button"
                className="pf-pill-btn"
                onClick={() => triggerGenerate(activeStyle, true)}
                disabled={isLoading}
              >
                <RefreshCw size={13} className={isLoading ? "spin" : ""} />
                <span>重新生成</span>
              </button>

              <button
                type="button"
                className="pf-diag-btn-primary"
                onClick={handleDownload}
              >
                <Download size={13} />
                <span>下载 SVG</span>
              </button>

              <button
                type="button"
                className="pf-icon-btn"
                onClick={() => setLightboxOpen(false)}
                aria-label="关闭全屏预览"
                title="关闭 (Esc)"
              >
                <X size={16} />
              </button>
            </div>
          </div>

          <div
            ref={viewportRef}
            className={`pf-lb-viewport ${zoom > 1 ? (dragging ? "panning" : "pannable") : ""}`}
            onClick={(e) => e.stopPropagation()}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
            onPointerCancel={onPointerUp}
          >
            <div
              className={`pf-lb-canvas style-${activeStyle} ${effectiveAdaptDark ? "adapt-dark" : ""} ${dragging ? "dragging" : ""}`}
              style={{
                transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
              }}
              dangerouslySetInnerHTML={{ __html: displayLightboxSvg }}
            />
            {isLoading && (
              <div className="pf-diag-overlay-busy">
                <RefreshCw size={22} className="spin" />
                <span>{aiName} 正在重绘矢量图解...</span>
              </div>
            )}
          </div>
        </div>
      )}
    </>
  );
};

export default DiagramCard;
