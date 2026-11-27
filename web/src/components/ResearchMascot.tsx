import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Minus, RotateCcw, SlidersHorizontal, X } from "lucide-react";
import {
  createDefinition,
  hasBlobShape,
  listBlobShapes,
  type BlobShape,
  type MascotDefinition,
  type RenderMode,
} from "../vendor/open-mascot/src/index.js";
import {
  createMascot,
  type MascotController,
} from "../vendor/open-mascot/src/web.js";
import "./ResearchMascot.css";

export interface ResearchMascotProps {
  mood: "idle" | "thinking" | "happy" | "curious" | "reading";
  theme: "light" | "dark";
  drawerOpen?: boolean;
  statusLabel?: string;
}

type MascotMood = ResearchMascotProps["mood"];
type PaletteId = "graphite" | "sky" | "coral" | "sage" | "sand";

interface PalettePreset {
  id: PaletteId;
  label: string;
  bodyColor: string;
  eyeColor: string;
}

interface StoredPrefs {
  shape: BlobShape;
  paletteId: PaletteId;
  renderMode: RenderMode;
  minimized: boolean;
  customPos: { x: number; y: number } | null;
}

const STORAGE_KEY = "paperflow_research_mascot_v1";
const POD_SIZE = 78;
const TUCKED_EST_WIDTH = 112;
const TUCKED_HEIGHT = 34;
const VIEWPORT_MARGIN = 16;
const DEFAULT_BOTTOM_GAP = 20;
const DEFAULT_RIGHT_GAP = 176;
const FAB_CLEARANCE = 14;
const DRAWER_OCCUPANCY_RIGHT = 462; // 448px drawer width + 14px right margin
const DRAWER_CLEARANCE = 16;
const NARROW_DRAWER_HIDE_BP = 960;
const DRAG_HYSTERESIS_PX = 8;
const POPOVER_WIDTH = 276;
const POPOVER_EST_HEIGHT = 356;

const PALETTES: readonly PalettePreset[] = [
  { id: "graphite", label: "Graphite", bodyColor: "#3a3a3c", eyeColor: "#f5f5f7" },
  { id: "sky", label: "Sky", bodyColor: "#5ac8fa", eyeColor: "#0c233c" },
  { id: "coral", label: "Coral", bodyColor: "#ff6b6b", eyeColor: "#2d1215" },
  { id: "sage", label: "Sage", bodyColor: "#76b893", eyeColor: "#14291f" },
  { id: "sand", label: "Sand", bodyColor: "#d9c2a3", eyeColor: "#2b2118" },
] as const;

// Verified animation keys in src/vendor/open-mascot/src/definition.js
const MOOD_TO_ANIMATION: Record<MascotMood, string> = {
  idle: "idle",
  thinking: "thinking",
  happy: "happy",
  curious: "curious",
  reading: "listening",
};

const MOOD_LABELS: Record<MascotMood, string> = {
  idle: "Ready",
  thinking: "Thinking",
  happy: "Delighted",
  curious: "Exploring",
  reading: "Reading",
};

// Verified starter motion keys in src/vendor/open-mascot/src/definition.js
const STARTER_MOTIONS: ReadonlyArray<{ key: string; label: string; once?: boolean }> = [
  { key: "idle", label: "Idle" },
  { key: "listening", label: "Listening" },
  { key: "thinking", label: "Thinking" },
  { key: "curious", label: "Curious" },
  { key: "happy", label: "Happy" },
  { key: "surprised", label: "Surprised", once: true },
  { key: "stand-tall", label: "Stand tall" },
  { key: "victory-bounce", label: "Bounce", once: true },
];

// Verified click reaction sequence (expressions + animations in definition.js)
const CLICK_REACTIONS: ReadonlyArray<
  { kind: "expression"; key: string; holdMs: number } | { kind: "animation"; key: string; holdMs?: number }
> = [
  { kind: "expression", key: "beaming", holdMs: 2100 },
  { kind: "animation", key: "victory-bounce" },
  { kind: "expression", key: "curious", holdMs: 2000 },
  { kind: "animation", key: "surprised" },
  { kind: "expression", key: "cheeky", holdMs: 2000 },
  { kind: "animation", key: "stand-tall", holdMs: 2600 },
];

const SHAPE_LABELS: Record<BlobShape, string> = {
  soft: "Soft",
  round: "Round",
  tall: "Tall",
  wide: "Wide",
  compact: "Compact",
  large: "Large",
  drop: "Drop",
};

function isValidPaletteId(value: unknown): value is PaletteId {
  return PALETTES.some((p) => p.id === value);
}

function isValidRenderMode(value: unknown): value is RenderMode {
  return value === "projected-3d" || value === "rigged-2d";
}

function loadStoredPrefs(): StoredPrefs {
  const defaults: StoredPrefs = {
    shape: "soft",
    paletteId: "sage",
    renderMode: "projected-3d",
    minimized: typeof window !== "undefined" ? window.innerWidth < 680 : false,
    customPos: null,
  };
  if (typeof window === "undefined") return defaults;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return defaults;
    const parsed = JSON.parse(raw) as Partial<StoredPrefs>;
    const shape: BlobShape =
      typeof parsed.shape === "string" && hasBlobShape(parsed.shape)
        ? (parsed.shape as BlobShape)
        : defaults.shape;
    const paletteId: PaletteId = isValidPaletteId(parsed.paletteId)
      ? parsed.paletteId
      : defaults.paletteId;
    const renderMode: RenderMode = isValidRenderMode(parsed.renderMode)
      ? parsed.renderMode
      : defaults.renderMode;
    const minimized = typeof parsed.minimized === "boolean" ? parsed.minimized : defaults.minimized;
    const customPos =
      parsed.customPos &&
      Number.isFinite(parsed.customPos.x) &&
      Number.isFinite(parsed.customPos.y)
        ? { x: parsed.customPos.x, y: parsed.customPos.y }
        : null;
    return { shape, paletteId, renderMode, minimized, customPos };
  } catch {
    return defaults;
  }
}

function saveStoredPrefs(prefs: StoredPrefs): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // Ignore private-mode or quota errors
  }
}

function clampValue(value: number, min: number, max: number): number {
  if (max < min) return min;
  return Math.min(max, Math.max(min, value));
}

// Apple soft-boundary rubber-banding (WWDC 2018 Designing Fluid Interfaces)
function rubberband(overshoot: number, dimension = 160, constant = 0.55): number {
  return (overshoot * dimension * constant) / (dimension + constant * Math.abs(overshoot));
}

// Apple exponential-decay momentum projection
function projectVelocity(velocityPxPerSec: number, decelerationRate = 0.991): number {
  return ((velocityPxPerSec / 1000) * decelerationRate) / (1 - decelerationRate);
}

function measureFabRightOccupancy(): number {
  if (typeof document === "undefined" || typeof window === "undefined") return 0;
  const fab = document.querySelector(".pf-fab-ai");
  if (!fab) return 0;
  const rect = fab.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return 0;
  return Math.max(0, window.innerWidth - rect.left);
}

function readSafeAreaInsets(el: HTMLElement | null): { bottom: number; right: number } {
  if (!el || typeof window === "undefined") return { bottom: 0, right: 0 };
  const styles = window.getComputedStyle(el);
  const bottom = parseFloat(styles.getPropertyValue("--pf-mascot-safe-bottom")) || 0;
  const right = parseFloat(styles.getPropertyValue("--pf-mascot-safe-right")) || 0;
  return { bottom, right };
}

function computeDockPosition(
  viewportW: number,
  viewportH: number,
  width: number,
  height: number,
  drawerOpen: boolean,
  fabRightOccupancy: number,
  safeBottom: number,
  safeRight: number
): { x: number; y: number } {
  const bottomInset = Math.max(DEFAULT_BOTTOM_GAP, safeBottom + 12);
  let rightInset = Math.max(DEFAULT_RIGHT_GAP, safeRight + 16);
  if (!drawerOpen && fabRightOccupancy > 0) {
    rightInset = Math.max(rightInset, fabRightOccupancy + FAB_CLEARANCE);
  }
  if (drawerOpen) {
    rightInset = Math.max(rightInset, DRAWER_OCCUPANCY_RIGHT + DRAWER_CLEARANCE);
  }
  const x = clampValue(viewportW - rightInset - width, VIEWPORT_MARGIN, viewportW - width - VIEWPORT_MARGIN);
  const y = clampValue(viewportH - bottomInset - height, VIEWPORT_MARGIN, viewportH - height - VIEWPORT_MARGIN);
  return { x, y };
}

function clampPointToViewport(
  point: { x: number; y: number },
  viewportW: number,
  viewportH: number,
  width: number,
  height: number,
  drawerOpen: boolean,
  safeBottom: number
): { x: number; y: number } {
  const minX = VIEWPORT_MARGIN;
  const maxXBase = viewportW - width - VIEWPORT_MARGIN;
  const maxX =
    drawerOpen && viewportW >= NARROW_DRAWER_HIDE_BP
      ? Math.min(maxXBase, viewportW - DRAWER_OCCUPANCY_RIGHT - DRAWER_CLEARANCE - width)
      : maxXBase;
  const minY = VIEWPORT_MARGIN;
  const maxY = viewportH - Math.max(VIEWPORT_MARGIN, safeBottom + 12) - height;
  return {
    x: clampValue(point.x, minX, maxX),
    y: clampValue(point.y, minY, maxY),
  };
}

export const ResearchMascot: React.FC<ResearchMascotProps> = ({
  mood,
  theme,
  drawerOpen = false,
  statusLabel,
}) => {
  const initialPrefs = useMemo(() => loadStoredPrefs(), []);
  const shapes = useMemo(() => listBlobShapes(), []);

  const [shape, setShape] = useState<BlobShape>(initialPrefs.shape);
  const [paletteId, setPaletteId] = useState<PaletteId>(initialPrefs.paletteId);
  const [renderMode, setRenderMode] = useState<RenderMode>(initialPrefs.renderMode);
  const [minimized, setMinimized] = useState<boolean>(initialPrefs.minimized);
  const [customPos, setCustomPos] = useState<{ x: number; y: number } | null>(initialPrefs.customPos);

  const [popoverOpen, setPopoverOpen] = useState(false);
  const [previewMotion, setPreviewMotion] = useState<string | null>(null);
  const [pressed, setPressed] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [animatingPos, setAnimatingPos] = useState(false);
  const [viewport, setViewport] = useState<{ w: number; h: number }>(() =>
    typeof window !== "undefined"
      ? { w: window.innerWidth, h: window.innerHeight }
      : { w: 1280, h: 800 }
  );
  const [fabOccupancy, setFabOccupancy] = useState<number>(() => measureFabRightOccupancy());
  const [reducedMotion, setReducedMotion] = useState<boolean>(() =>
    typeof window !== "undefined" && typeof window.matchMedia === "function"
      ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
      : false
  );
  const [tuckedWidth, setTuckedWidth] = useState<number>(TUCKED_EST_WIDTH);

  const rootRef = useRef<HTMLDivElement | null>(null);
  const stageRef = useRef<HTMLDivElement | null>(null);
  const tuckedBtnRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const controllerRef = useRef<MascotController | null>(null);
  const appliedDefRef = useRef<MascotDefinition | null>(null);

  const moodRef = useRef<MascotMood>(mood);
  const minimizedRef = useRef<boolean>(minimized);
  const previewMotionRef = useRef<string | null>(previewMotion);
  const draggingRef = useRef<boolean>(false);
  const reducedMotionRef = useRef<boolean>(reducedMotion);
  const hiddenByNarrowDrawerRef = useRef<boolean>(false);
  const reactionIndexRef = useRef<number>(0);
  const reactionTimerRef = useRef<number | null>(null);
  const springRafRef = useRef<number>(0);
  const gazeRafRef = useRef<number>(0);
  const pendingPointerRef = useRef<{ x: number; y: number } | null>(null);

  moodRef.current = mood;
  minimizedRef.current = minimized;
  previewMotionRef.current = previewMotion;
  reducedMotionRef.current = reducedMotion;

  const palette = useMemo(
    () => PALETTES.find((p) => p.id === paletteId) ?? PALETTES[3],
    [paletteId]
  );

  const mascotDefinition: MascotDefinition = useMemo(
    () =>
      createDefinition({
        name: "PaperFlow Companion",
        shape,
        renderMode,
        color: palette.bodyColor,
        eyeColor: palette.eyeColor,
        eyeShape: "capsule",
        stageColor: theme === "dark" ? "#1c1c1e" : "#f5f5f7",
      }),
    [shape, renderMode, palette.bodyColor, palette.eyeColor, theme]
  );

  const hiddenByNarrowDrawer = false;
  hiddenByNarrowDrawerRef.current = hiddenByNarrowDrawer;

  const activeBoxSize = useMemo(
    () =>
      minimized
        ? { w: tuckedWidth, h: TUCKED_HEIGHT }
        : { w: POD_SIZE, h: POD_SIZE },
    [minimized, tuckedWidth]
  );

  const computeTargetPos = useCallback(
    (overrideCustom?: { x: number; y: number } | null) => {
      const safe = readSafeAreaInsets(rootRef.current);
      const custom = overrideCustom !== undefined ? overrideCustom : customPos;
      if (custom && !minimized) {
        return clampPointToViewport(
          custom,
          viewport.w,
          viewport.h,
          activeBoxSize.w,
          activeBoxSize.h,
          drawerOpen,
          safe.bottom
        );
      }
      return computeDockPosition(
        viewport.w,
        viewport.h,
        activeBoxSize.w,
        activeBoxSize.h,
        drawerOpen,
        fabOccupancy,
        safe.bottom,
        safe.right
      );
    },
    [customPos, minimized, viewport.w, viewport.h, activeBoxSize.w, activeBoxSize.h, drawerOpen, fabOccupancy]
  );

  const [pos, setPos] = useState<{ x: number; y: number }>(() => {
    const w = typeof window !== "undefined" ? window.innerWidth : 1280;
    const h = typeof window !== "undefined" ? window.innerHeight : 800;
    const boxW = initialPrefs.minimized ? TUCKED_EST_WIDTH : POD_SIZE;
    const boxH = initialPrefs.minimized ? TUCKED_HEIGHT : POD_SIZE;
    if (initialPrefs.customPos && !initialPrefs.minimized) {
      return clampPointToViewport(initialPrefs.customPos, w, h, boxW, boxH, drawerOpen, 0);
    }
    return computeDockPosition(w, h, boxW, boxH, drawerOpen, measureFabRightOccupancy(), 0, 0);
  });

  const posRef = useRef<{ x: number; y: number }>(pos);
  const velRef = useRef<{ x: number; y: number }>({ x: 0, y: 0 });

  const applyTransformImmediate = useCallback((x: number, y: number) => {
    posRef.current = { x, y };
    if (rootRef.current) {
      rootRef.current.style.transform = `translate3d(${x.toFixed(2)}px, ${y.toFixed(2)}px, 0)`;
    }
  }, []);

  const stopSpring = useCallback(() => {
    if (springRafRef.current) {
      window.cancelAnimationFrame(springRafRef.current);
      springRafRef.current = 0;
    }
    setAnimatingPos(false);
  }, []);

  // Interruptible independent X & Y spring (WWDC 2018 damping ratio + response model)
  const animateSpringTo = useCallback(
    (
      target: { x: number; y: number },
      options?: { velocity?: { x: number; y: number }; dampingRatio?: number; response?: number }
    ) => {
      stopSpring();
      if (reducedMotionRef.current) {
        velRef.current = { x: 0, y: 0 };
        applyTransformImmediate(target.x, target.y);
        setPos(target);
        return;
      }

      const dampingRatio = options?.dampingRatio ?? 1.0;
      const response = options?.response ?? 0.36;
      const stiffness = ((2 * Math.PI) / response) ** 2;
      const damping = (4 * Math.PI * dampingRatio) / response;

      let x = posRef.current.x;
      let y = posRef.current.y;
      let vx = options?.velocity?.x ?? velRef.current.x;
      let vy = options?.velocity?.y ?? velRef.current.y;
      let lastTime = performance.now();

      setAnimatingPos(true);

      const step = (now: number) => {
        const dt = Math.min(0.032, Math.max(0.001, (now - lastTime) / 1000));
        lastTime = now;

        // Semi-implicit Euler integration on independent X and Y springs
        const ax = -stiffness * (x - target.x) - damping * vx;
        const ay = -stiffness * (y - target.y) - damping * vy;
        vx += ax * dt;
        vy += ay * dt;
        x += vx * dt;
        y += vy * dt;

        velRef.current = { x: vx, y: vy };
        applyTransformImmediate(x, y);

        const doneX = Math.abs(x - target.x) < 0.35 && Math.abs(vx) < 4;
        const doneY = Math.abs(y - target.y) < 0.35 && Math.abs(vy) < 4;
        if (doneX && doneY) {
          velRef.current = { x: 0, y: 0 };
          applyTransformImmediate(target.x, target.y);
          setPos(target);
          springRafRef.current = 0;
          setAnimatingPos(false);
          return;
        }
        springRafRef.current = window.requestAnimationFrame(step);
      };

      springRafRef.current = window.requestAnimationFrame(step);
    },
    [applyTransformImmediate, stopSpring]
  );

  // Paint & verify visible transform synchronously before frame without React clobbering live drags/springs
  useLayoutEffect(() => {
    const safeX = Number.isFinite(posRef.current.x) ? posRef.current.x : computeTargetPos().x;
    const safeY = Number.isFinite(posRef.current.y) ? posRef.current.y : computeTargetPos().y;
    const clamped = clampPointToViewport(
      { x: safeX, y: safeY },
      viewport.w,
      viewport.h,
      activeBoxSize.w,
      activeBoxSize.h,
      drawerOpen,
      readSafeAreaInsets(rootRef.current).bottom
    );
    applyTransformImmediate(clamped.x, clamped.y);
  }, [applyTransformImmediate, minimized, renderMode, viewport.w, viewport.h, activeBoxSize.w, activeBoxSize.h, drawerOpen, computeTargetPos]);

  // Measure actual rendered width of tucked pill so it never overlaps Ask Gemini 4
  const trimmedStatus = statusLabel?.trim() || "";
  useLayoutEffect(() => {
    if (!minimized || !tuckedBtnRef.current) return;
    const measured = Math.ceil(tuckedBtnRef.current.getBoundingClientRect().width);
    if (measured > 0 && Math.abs(measured - tuckedWidth) > 1) {
      setTuckedWidth(measured);
    }
  }, [minimized, trimmedStatus, tuckedWidth]);

  // Sync preferences to localStorage
  useEffect(() => {
    saveStoredPrefs({ shape, paletteId, renderMode, minimized, customPos });
  }, [shape, paletteId, renderMode, minimized, customPos]);

  // Listen for OS prefers-reduced-motion changes
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = (e: MediaQueryListEvent) => setReducedMotion(e.matches);
    setReducedMotion(mq.matches);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  // Track viewport resize & Ask Gemini 4 FAB geometry
  useEffect(() => {
    const syncMetrics = () => {
      setViewport({ w: window.innerWidth, h: window.innerHeight });
      setFabOccupancy(measureFabRightOccupancy());
    };
    syncMetrics();
    window.addEventListener("resize", syncMetrics, { passive: true });
    const raf = window.requestAnimationFrame(syncMetrics);
    return () => {
      window.removeEventListener("resize", syncMetrics);
      window.cancelAnimationFrame(raf);
    };
  }, [drawerOpen]);

  // Smoothly re-anchor whenever dock metrics, drawerOpen, or minimized changes
  useEffect(() => {
    if (draggingRef.current) return;
    const target = computeTargetPos();
    const dx = Math.abs(target.x - posRef.current.x);
    const dy = Math.abs(target.y - posRef.current.y);
    if (dx < 0.5 && dy < 0.5) {
      applyTransformImmediate(target.x, target.y);
      return;
    }
    animateSpringTo(target, { dampingRatio: 1.0, response: 0.34 });
  }, [computeTargetPos, animateSpringTo, applyTransformImmediate]);

  // Clear pending timers/RAFs on unmount
  useEffect(() => {
    return () => {
      stopSpring();
      if (reactionTimerRef.current !== null) {
        window.clearTimeout(reactionTimerRef.current);
      }
      if (gazeRafRef.current) {
        window.cancelAnimationFrame(gazeRafRef.current);
      }
    };
  }, [stopSpring]);

  const clearReactionTimer = useCallback(() => {
    if (reactionTimerRef.current !== null) {
      window.clearTimeout(reactionTimerRef.current);
      reactionTimerRef.current = null;
    }
  }, []);

  // Mount & manage open-mascot runtime
  const initialDefRef = useRef<MascotDefinition>(mascotDefinition);
  initialDefRef.current = mascotDefinition;

  useEffect(() => {
    if (minimized) {
      if (controllerRef.current) {
        controllerRef.current.destroy();
        controllerRef.current = null;
      }
      return;
    }
    const host = stageRef.current;
    if (!host) return;

    const initialAnim = MOOD_TO_ANIMATION[moodRef.current] ?? "idle";
    const initialDef = initialDefRef.current;
    let controller: MascotController | null = null;
    try {
      controller = createMascot(host, {
        definition: initialDef,
        animation: initialAnim,
        autoplay: !document.hidden && !hiddenByNarrowDrawerRef.current,
        reducedMotion,
        onComplete: () => {
          setPreviewMotion(null);
          const ctrl = controllerRef.current;
          if (!ctrl) return;
          ctrl.play(MOOD_TO_ANIMATION[moodRef.current] ?? "idle");
          if (document.hidden || hiddenByNarrowDrawerRef.current) {
            ctrl.pause();
          }
        },
      });
      controller.element.setAttribute("width", "100%");
      controller.element.setAttribute("height", "100%");
    } catch (err) {
      console.error("Failed to mount mascot in mode", renderMode, err);
      if (renderMode !== "projected-3d") {
        setRenderMode("projected-3d");
      }
      return;
    }
    controllerRef.current = controller;
    appliedDefRef.current = initialDef;

    return () => {
      clearReactionTimer();
      controller?.destroy();
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
      appliedDefRef.current = null;
    };
  }, [minimized, reducedMotion, renderMode, clearReactionTimer]);

  // Live-update definition (shape, palette, theme) with smooth pose bridging
  useEffect(() => {
    const controller = controllerRef.current;
    if (!controller || minimized || appliedDefRef.current === mascotDefinition) return;
    appliedDefRef.current = mascotDefinition;
    try {
      controller.setDefinition(mascotDefinition);
      controller.element.setAttribute("width", "100%");
      controller.element.setAttribute("height", "100%");
      const targetAnim = previewMotionRef.current ?? MOOD_TO_ANIMATION[moodRef.current] ?? "idle";
      if (!document.hidden && !hiddenByNarrowDrawerRef.current && controller.getState().animationKey !== targetAnim) {
        controller.play(targetAnim);
      }
    } catch (err) {
      console.error("Failed to update mascot definition:", err);
      if (renderMode !== "projected-3d") {
        setRenderMode("projected-3d");
      }
    }
  }, [mascotDefinition, minimized, renderMode]);

  // Global summon / rescue listener (from header icon or Electron system tray)
  useEffect(() => {
    const onSummon = () => {
      const wasMinimized = minimizedRef.current;
      setMinimized(false);
      setCustomPos(null);
      const safe = readSafeAreaInsets(rootRef.current);
      const target = computeDockPosition(
        window.innerWidth,
        window.innerHeight,
        POD_SIZE,
        POD_SIZE,
        drawerOpen,
        measureFabRightOccupancy(),
        safe.bottom,
        safe.right
      );
      setPos(target);
      animateSpringTo(target, { dampingRatio: 0.9, response: 0.34 });
      setPopoverOpen((prev) => (wasMinimized ? true : !prev));
      window.setTimeout(() => {
        try {
          controllerRef.current?.play("victory-bounce");
        } catch {}
      }, 90);
    };
    window.addEventListener("paperflow:summon-mascot", onSummon);
    return () => window.removeEventListener("paperflow:summon-mascot", onSummon);
  }, [drawerOpen, animateSpringTo]);

  // React to PaperFlow mood changes
  useEffect(() => {
    clearReactionTimer();
    setPreviewMotion(null);
    const controller = controllerRef.current;
    if (!controller || minimized) return;
    const targetAnim = MOOD_TO_ANIMATION[mood] ?? "idle";
    const state = controller.getState();
    if (state.animationKey !== targetAnim || state.staticExpression !== null || !state.playing) {
      controller.play(targetAnim);
      if (document.hidden) {
        controller.pause();
      }
    }
  }, [mood, minimized, clearReactionTimer]);

  // Pause animation when tab is hidden or narrow drawer hides the mascot
  useEffect(() => {
    const syncVisibility = () => {
      const controller = controllerRef.current;
      if (!controller) return;
      if (document.hidden || hiddenByNarrowDrawer) {
        controller.clearLookTarget();
        controller.pause();
      } else {
        const state = controller.getState();
        if (!state.staticExpression) {
          controller.resume();
        }
      }
    };
    syncVisibility();
    document.addEventListener("visibilitychange", syncVisibility);
    return () => document.removeEventListener("visibilitychange", syncVisibility);
  }, [hiddenByNarrowDrawer, minimized]);

  // Subtle global pointer gaze tracking (rAF-throttled, zero layout reflow)
  useEffect(() => {
    if (minimized || reducedMotion || hiddenByNarrowDrawer) return;

    const flushGaze = () => {
      gazeRafRef.current = 0;
      const controller = controllerRef.current;
      const pt = pendingPointerRef.current;
      if (!controller || !pt || document.hidden || draggingRef.current) return;

      const centerX = posRef.current.x + POD_SIZE / 2;
      const centerY = posRef.current.y + POD_SIZE / 2;
      const radius = 340;
      const nx = Math.tanh((pt.x - centerX) / radius);
      const ny = Math.tanh((pt.y - centerY) / radius);
      controller.setLookTarget({ x: nx, y: ny });
    };

    const onPointerMove = (e: PointerEvent) => {
      if (draggingRef.current) return;
      pendingPointerRef.current = { x: e.clientX, y: e.clientY };
      if (!gazeRafRef.current) {
        gazeRafRef.current = window.requestAnimationFrame(flushGaze);
      }
    };

    const onPointerLeave = () => {
      pendingPointerRef.current = null;
      if (gazeRafRef.current) {
        window.cancelAnimationFrame(gazeRafRef.current);
        gazeRafRef.current = 0;
      }
      controllerRef.current?.clearLookTarget();
    };

    window.addEventListener("pointermove", onPointerMove, { passive: true });
    document.documentElement.addEventListener("pointerleave", onPointerLeave);
    window.addEventListener("blur", onPointerLeave);

    return () => {
      window.removeEventListener("pointermove", onPointerMove);
      document.documentElement.removeEventListener("pointerleave", onPointerLeave);
      window.removeEventListener("blur", onPointerLeave);
      if (gazeRafRef.current) {
        window.cancelAnimationFrame(gazeRafRef.current);
        gazeRafRef.current = 0;
      }
    };
  }, [minimized, reducedMotion, hiddenByNarrowDrawer]);

  // Close Studio popover on Escape or outside click
  useEffect(() => {
    if (!popoverOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setPopoverOpen(false);
      }
    };
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (rootRef.current?.contains(target)) return;
      if (target instanceof Element && target.closest("[data-mascot-summon]")) return;
      setPopoverOpen(false);
    };
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("pointerdown", onPointerDown, true);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("pointerdown", onPointerDown, true);
    };
  }, [popoverOpen]);

  // Cycle delightful open-mascot click reaction
  const triggerClickReaction = useCallback(() => {
    const controller = controllerRef.current;
    if (!controller || minimizedRef.current) return;
    clearReactionTimer();
    setPreviewMotion(null);

    const reaction = CLICK_REACTIONS[reactionIndexRef.current % CLICK_REACTIONS.length];
    reactionIndexRef.current += 1;

    if (reaction.kind === "expression") {
      controller.setExpression(reaction.key);
      reactionTimerRef.current = window.setTimeout(() => {
        reactionTimerRef.current = null;
        const ctrl = controllerRef.current;
        if (!ctrl) return;
        ctrl.play(MOOD_TO_ANIMATION[moodRef.current] ?? "idle");
        if (document.hidden || hiddenByNarrowDrawerRef.current) {
          ctrl.pause();
        }
      }, reaction.holdMs);
    } else {
      controller.play(reaction.key);
      if (reaction.holdMs) {
        reactionTimerRef.current = window.setTimeout(() => {
          reactionTimerRef.current = null;
          const ctrl = controllerRef.current;
          if (!ctrl) return;
          ctrl.play(MOOD_TO_ANIMATION[moodRef.current] ?? "idle");
          if (document.hidden || hiddenByNarrowDrawerRef.current) {
            ctrl.pause();
          }
        }, reaction.holdMs);
      }
    }
  }, [clearReactionTimer]);

  // 1:1 Pointer Events Dragging with grab offset, 8px hysteresis, rubber-banding & momentum settle
  const dragSessionRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    grabOffsetX: number;
    grabOffsetY: number;
    didDrag: boolean;
    samples: Array<{ x: number; y: number; t: number }>;
  } | null>(null);

  const handlePodPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    stopSpring(); // Interrupt live flight from current presentation position
    velRef.current = { x: 0, y: 0 };
    setPressed(true);

    dragSessionRef.current = {
      pointerId: e.pointerId,
      startX: e.clientX,
      startY: e.clientY,
      grabOffsetX: e.clientX - posRef.current.x,
      grabOffsetY: e.clientY - posRef.current.y,
      didDrag: false,
      samples: [{ x: posRef.current.x, y: posRef.current.y, t: performance.now() }],
    };
  };

  const handlePodPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const session = dragSessionRef.current;
    if (!session || session.pointerId !== e.pointerId) return;

    const travel = Math.hypot(e.clientX - session.startX, e.clientY - session.startY);
    if (!session.didDrag) {
      if (travel < DRAG_HYSTERESIS_PX) return;
      session.didDrag = true;
      draggingRef.current = true;
      setDragging(true);
      setPopoverOpen(false);
    }

    const safe = readSafeAreaInsets(rootRef.current);
    const minX = VIEWPORT_MARGIN;
    const maxXBase = viewport.w - POD_SIZE - VIEWPORT_MARGIN;
    const maxX =
      drawerOpen && viewport.w >= NARROW_DRAWER_HIDE_BP
        ? Math.min(maxXBase, viewport.w - DRAWER_OCCUPANCY_RIGHT - DRAWER_CLEARANCE - POD_SIZE)
        : maxXBase;
    const minY = VIEWPORT_MARGIN;
    const maxY = viewport.h - Math.max(VIEWPORT_MARGIN, safe.bottom + 12) - POD_SIZE;

    const rawX = e.clientX - session.grabOffsetX;
    const rawY = e.clientY - session.grabOffsetY;

    let nextX = rawX;
    if (rawX < minX) nextX = minX - rubberband(minX - rawX);
    else if (rawX > maxX) nextX = maxX + rubberband(rawX - maxX);

    let nextY = rawY;
    if (rawY < minY) nextY = minY - rubberband(minY - rawY);
    else if (rawY > maxY) nextY = maxY + rubberband(rawY - maxY);

    const now = performance.now();
    const prev = session.samples[session.samples.length - 1];
    session.samples.push({ x: nextX, y: nextY, t: now });
    while (session.samples.length > 6 && now - session.samples[0].t > 90) {
      session.samples.shift();
    }

    applyTransformImmediate(nextX, nextY);

    // Subtle gaze lean in direction of drag velocity
    if (controllerRef.current && !reducedMotionRef.current && prev) {
      const dt = Math.max(8, now - prev.t);
      const vx = ((nextX - prev.x) / dt) * 16;
      const vy = ((nextY - prev.y) / dt) * 16;
      controllerRef.current.setLookTarget({
        x: clampValue(vx / 14, -1, 1),
        y: clampValue(vy / 14, -1, 1),
      });
    }
  };

  const finishDrag = (e: React.PointerEvent<HTMLDivElement>, cancelled: boolean) => {
    const session = dragSessionRef.current;
    if (!session || session.pointerId !== e.pointerId) return;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) {
      e.currentTarget.releasePointerCapture(e.pointerId);
    }
    dragSessionRef.current = null;
    setPressed(false);

    if (!session.didDrag) {
      if (!cancelled) {
        triggerClickReaction();
      }
      return;
    }

    draggingRef.current = false;
    setDragging(false);
    controllerRef.current?.clearLookTarget();

    // Compute release velocity from recent pointer history
    const samples = session.samples;
    let vx = 0;
    let vy = 0;
    if (samples.length >= 2) {
      const first = samples[0];
      const last = samples[samples.length - 1];
      const dtSec = Math.max(0.012, (last.t - first.t) / 1000);
      vx = clampValue((last.x - first.x) / dtSec, -1800, 1800);
      vy = clampValue((last.y - first.y) / dtSec, -1800, 1800);
    }

    const safe = readSafeAreaInsets(rootRef.current);
    const projected = {
      x: posRef.current.x + (reducedMotionRef.current ? 0 : projectVelocity(vx, 0.99)),
      y: posRef.current.y + (reducedMotionRef.current ? 0 : projectVelocity(vy, 0.99)),
    };
    const landed = clampPointToViewport(
      projected,
      viewport.w,
      viewport.h,
      POD_SIZE,
      POD_SIZE,
      drawerOpen,
      safe.bottom
    );

    const speed = Math.hypot(vx, vy);
    setCustomPos(landed);
    animateSpringTo(landed, {
      velocity: { x: vx, y: vy },
      dampingRatio: speed > 260 ? 0.84 : 1.0,
      response: 0.36,
    });
  };

  const handlePodKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      triggerClickReaction();
    }
  };

  const handleTriggerMotion = (key: string) => {
    const controller = controllerRef.current;
    if (!controller) return;
    clearReactionTimer();
    setPreviewMotion(key);
    controller.play(key);
  };

  const handleResetPosition = () => {
    setCustomPos(null);
    const target = computeTargetPos(null);
    animateSpringTo(target, { dampingRatio: 1.0, response: 0.36 });
  };

  // Compute safe non-clipping popover placement anchored to the pod
  const popoverPlacement = useMemo(() => {
    const placeAbove = pos.y >= POPOVER_EST_HEIGHT + 24;
    const idealLeft = POD_SIZE - POPOVER_WIDTH;
    const minLeft = 12 - pos.x;
    const maxLeft = viewport.w - POPOVER_WIDTH - 12 - pos.x;
    const clampedLeft = clampValue(idealLeft, minLeft, maxLeft);
    const originX = clampValue(POD_SIZE / 2 - clampedLeft, 24, POPOVER_WIDTH - 24);
    const originY = placeAbove ? "100%" : "0%";
    return {
      placeAbove,
      left: clampedLeft,
      transformOrigin: `${Math.round(originX)}px ${originY}`,
    };
  }, [pos.x, pos.y, viewport.w]);

  // Place optional statusLabel on left side unless pod is near left edge
  const statusOnRight = pos.x < 180;

  return (
    <div
      ref={rootRef}
      className={`pf-mascot-root ${theme === "dark" ? "is-dark" : "is-light"}`}
      data-dragging={dragging ? "true" : "false"}
      data-animating={animatingPos ? "true" : "false"}
      data-popover-open={popoverOpen ? "true" : "false"}
      data-hidden={hiddenByNarrowDrawer ? "true" : "false"}
    >
      {minimized ? (
        <button
          ref={tuckedBtnRef}
          type="button"
          className="pf-mascot-tucked-pill"
          aria-label="Restore research companion"
          title="Restore research companion"
          onClick={() => setMinimized(false)}
        >
          <span
            className="pf-mascot-tucked-dot"
            style={{ backgroundColor: palette.bodyColor }}
            aria-hidden="true"
          />
          <span className="pf-mascot-tucked-label">
            {trimmedStatus || "Companion"}
          </span>
        </button>
      ) : (
        <div className="pf-mascot-anchor">
          {/* Subtle Hover Action Bar */}
          <div className="pf-mascot-controls-bridge">
            <div className="pf-mascot-controls">
              <button
                type="button"
                className="pf-mascot-mini-btn"
                aria-label="Customize research companion"
                aria-expanded={popoverOpen}
                aria-haspopup="dialog"
                title="Customize companion"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  setPos({ ...posRef.current });
                  setPopoverOpen((prev) => !prev);
                }}
              >
                <SlidersHorizontal size={12} strokeWidth={2.1} />
              </button>
              <button
                type="button"
                className="pf-mascot-mini-btn"
                aria-label="Minimize research companion"
                title="Minimize companion"
                onPointerDown={(e) => e.stopPropagation()}
                onClick={(e) => {
                  e.stopPropagation();
                  setPopoverOpen(false);
                  setMinimized(true);
                }}
              >
                <Minus size={12} strokeWidth={2.2} />
              </button>
            </div>
          </div>

          {/* Optional Live Status Caption Pill */}
          {trimmedStatus && !popoverOpen && (
            <div
              className={`pf-mascot-status-pill ${statusOnRight ? "side-right" : ""}`}
              role="status"
              aria-live="polite"
            >
              <span className="pf-mascot-status-dot" data-mood={mood} aria-hidden="true" />
              <span className="pf-mascot-status-text">{trimmedStatus}</span>
            </div>
          )}

          {/* Main Draggable Frosted Glass Pod */}
          <div
            role="button"
            tabIndex={0}
            className="pf-mascot-pod"
            data-pressed={pressed ? "true" : "false"}
            data-dragging={dragging ? "true" : "false"}
            aria-label={
              trimmedStatus
                ? `PaperFlow research companion (${MOOD_LABELS[mood]}: ${trimmedStatus}). Click to react or drag to reposition.`
                : `PaperFlow research companion (${MOOD_LABELS[mood]}). Click to react or drag to reposition.`
            }
            onPointerDown={handlePodPointerDown}
            onPointerMove={handlePodPointerMove}
            onPointerUp={(e) => finishDrag(e, false)}
            onPointerCancel={(e) => finishDrag(e, true)}
            onKeyDown={handlePodKeyDown}
          >
            <div ref={stageRef} className="pf-mascot-stage" aria-hidden="true" />
          </div>

          {/* Anchored Frosted Studio Customizer Popover */}
          {popoverOpen && (
            <div
              ref={popoverRef}
              role="dialog"
              aria-label="Research companion studio"
              className={`pf-mascot-popover ${
                popoverPlacement.placeAbove ? "place-above" : "place-below"
              }`}
              style={{
                left: `${popoverPlacement.left}px`,
                transformOrigin: popoverPlacement.transformOrigin,
              }}
              onPointerDown={(e) => e.stopPropagation()}
            >
              <div className="pf-mascot-pop-head">
                <div className="pf-mascot-pop-title-wrap">
                  <h3 className="pf-mascot-pop-title">Companion Studio</h3>
                  <p className="pf-mascot-pop-sub">
                    {trimmedStatus ? `${MOOD_LABELS[mood]} · ${trimmedStatus}` : `State · ${MOOD_LABELS[mood]}`}
                  </p>
                </div>
                <button
                  type="button"
                  className="pf-mascot-mini-btn"
                  aria-label="Close companion studio"
                  onClick={() => setPopoverOpen(false)}
                >
                  <X size={13} strokeWidth={2.2} />
                </button>
              </div>

              {/* Palette Picker */}
              <div className="pf-mascot-pop-section">
                <span className="pf-mascot-pop-label">Finish</span>
                <div className="pf-mascot-swatches" role="radiogroup" aria-label="Companion color">
                  {PALETTES.map((p) => {
                    const active = paletteId === p.id;
                    return (
                      <button
                        key={p.id}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        className={`pf-mascot-swatch ${active ? "active" : ""}`}
                        onClick={() => setPaletteId(p.id)}
                      >
                        <span
                          className="pf-mascot-swatch-dot"
                          style={{ backgroundColor: p.bodyColor }}
                          aria-hidden="true"
                        />
                        <span>{p.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Shape Presets (verified against src/shapes.js) */}
              <div className="pf-mascot-pop-section">
                <span className="pf-mascot-pop-label">Shape</span>
                <div className="pf-mascot-chips" role="radiogroup" aria-label="Companion shape">
                  {shapes.map((s) => {
                    const active = shape === s;
                    return (
                      <button
                        key={s}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        className={`pf-mascot-chip ${active ? "active" : ""}`}
                        onClick={() => setShape(s)}
                      >
                        {SHAPE_LABELS[s] ?? s}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Render Mode */}
              <div className="pf-mascot-pop-section">
                <span className="pf-mascot-pop-label">Render Mode</span>
                <div className="pf-mascot-segmented" role="radiogroup" aria-label="Render mode">
                  <button
                    type="button"
                    role="radio"
                    aria-checked={renderMode === "projected-3d"}
                    className={renderMode === "projected-3d" ? "active" : ""}
                    onClick={() => setRenderMode("projected-3d")}
                  >
                    Projected 3D
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={renderMode === "rigged-2d"}
                    className={renderMode === "rigged-2d" ? "active" : ""}
                    onClick={() => setRenderMode("rigged-2d")}
                  >
                    Rigged 2D
                  </button>
                </div>
              </div>

              {/* Starter Motions (verified against src/definition.js) */}
              <div className="pf-mascot-pop-section">
                <span className="pf-mascot-pop-label">Motions</span>
                <div className="pf-mascot-chips">
                  {STARTER_MOTIONS.map((m) => {
                    const activeAnim = previewMotion ?? MOOD_TO_ANIMATION[mood];
                    const active = activeAnim === m.key;
                    return (
                      <button
                        key={m.key}
                        type="button"
                        className={`pf-mascot-chip ${active ? "active" : ""}`}
                        onClick={() => handleTriggerMotion(m.key)}
                      >
                        {m.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Footer */}
              <div className="pf-mascot-pop-foot">
                <button
                  type="button"
                  className="pf-mascot-foot-btn"
                  disabled={!customPos}
                  onClick={handleResetPosition}
                >
                  <RotateCcw size={11} strokeWidth={2.2} />
                  <span>Reset position</span>
                </button>
                <button
                  type="button"
                  className="pf-mascot-foot-btn"
                  onClick={() => {
                    setPopoverOpen(false);
                    setMinimized(true);
                  }}
                >
                  <Minus size={11} strokeWidth={2.2} />
                  <span>Minimize</span>
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default ResearchMascot;
