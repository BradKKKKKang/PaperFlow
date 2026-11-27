import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import "katex/dist/katex.min.css";
import {
  AlertTriangle,
  ArrowUp,
  Bookmark,
  BookMarked,
  BookOpen,
  Check,
  ChevronRight,
  Clock,
  Code2,
  Compass,
  ExternalLink,
  FileText,
  Flame,
  Globe,
  Inbox,
  Layers,
  Loader2,
  Moon,
  Plus,
  Radar,
  Radio,
  RefreshCw,
  Search,
  Settings,
  Smile,
  Sparkles,
  Star,
  Sun,
  Trash2,
  X,
} from "lucide-react";
import {
  api,
  AppSettingsSummary,
  ChatMessage,
  DiagramStyle,
  HealthInfo,
  QueueStatus,
  ResearchItem,
  SourceDetail,
  SourceGroup,
} from "./api";
import BrandLogo from "./components/BrandLogo";
import DiagramCard from "./components/DiagramCard";
import FocusTopicsModal, { FocusModalTab } from "./components/FocusTopicsModal";
import OnboardingModal from "./components/OnboardingModal";
import ResearchMascot from "./components/ResearchMascot";
import WatchlistModal from "./components/WatchlistModal";
import { renderMarkdownWithMath } from "./markdown";

type SmartView = "all" | "digest" | "deep_read" | "summarized" | "starred" | "unread";

const SOURCE_LABELS: Record<string, { label: string; color: string }> = {
  arxiv: { label: "arXiv", color: "#ef4444" },
  huggingface: { label: "Hugging Face", color: "#f59e0b" },
  physical_intelligence: { label: "Physical Intelligence", color: "#8b5cf6" },
  google_deepmind: { label: "Google DeepMind", color: "#3b82f6" },
  google_research: { label: "Google Research", color: "#10b981" },
  nvidia_developer: { label: "NVIDIA Tech", color: "#65a30d" },
  nvidia_blog: { label: "NVIDIA Blog", color: "#84cc16" },
  manual_blog: { label: "手动收录", color: "#64748b" },
};

function sourceMeta(name: string) {
  if (SOURCE_LABELS[name]) return SOURCE_LABELS[name];
  if (name.startsWith("x_")) return { label: `X · ${name.slice(2)}`, color: "#0ea5e9" };
  if (name.startsWith("gh_")) return { label: `GitHub · ${name.slice(3)}`, color: "#6366f1" };
  return { label: name.replace(/_/g, " "), color: "#64748b" };
}

const ELSE_SOURCE_NAMES = new Set([
  "manual_blog",
  "weekly_robotics",
  "interconnects_ai",
  "import_ai",
  "ahead_of_ai",
  "the_batch",
  "bens_bites",
]);

function classifySourceGroupClient(name: string, sourceType?: string): SourceGroup {
  if (name === "arxiv") return "arxiv";
  if (name === "huggingface") return "huggingface";
  if (name.startsWith("x_") || sourceType === "social") return "x";
  if (name.startsWith("gh_")) return "github";
  if (ELSE_SOURCE_NAMES.has(name)) return "else";
  if (!sourceType || sourceType === "blog" || sourceType === "tech_report") return "blog";
  return "else";
}

function isPlaceholderTldr(item: ResearchItem): boolean {
  const raw = (item.tldr_zh || "").trim();
  if (!raw || raw.startsWith("[待配置")) return true;
  const hasBreakdown = Boolean(
    item.score_breakdown?.sub_scores && Object.keys(item.score_breakdown.sub_scores).length > 0
  );
  if (
    !hasBreakdown &&
    (item.why_it_matters === "基于本地关键词与来源权重初筛命中。" ||
      item.why_it_matters === "来自订阅源常规收录。")
  ) {
    return true;
  }
  return false;
}

const SOURCE_GROUP_META: ReadonlyArray<{
  id: SourceGroup;
  label: string;
  dotColor: string;
  expandable?: boolean;
}> = [
  { id: "arxiv", label: "arXiv", dotColor: "#ef4444" },
  { id: "x", label: "X", dotColor: "#0ea5e9", expandable: true },
  { id: "huggingface", label: "Hugging Face", dotColor: "#f59e0b" },
  { id: "github", label: "GitHub", dotColor: "#6366f1", expandable: true },
  { id: "blog", label: "Blog", dotColor: "#10b981", expandable: true },
  { id: "else", label: "Else", dotColor: "#8e8e93", expandable: true },
];

function formatCardDate(iso?: string): string {
  if (!iso) return "";
  const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (!m) return "";
  const currentYear = String(new Date().getFullYear());
  return m[1] === currentYear ? `${m[2]}-${m[3]}` : `${m[1]}-${m[2]}-${m[3]}`;
}

function formatFullDate(iso?: string): string {
  if (!iso) return "";
  const m = iso.match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : "";
}

function sortItemsClient(list: ResearchItem[], sortBy: "score" | "published" | "upvotes"): ResearchItem[] {
  const copy = [...list];
  if (sortBy === "published") {
    copy.sort((a, b) => {
      const aHas = Boolean(a.published_at);
      const bHas = Boolean(b.published_at);
      if (aHas !== bHas) return aHas ? -1 : 1;
      if (aHas && bHas && a.published_at !== b.published_at) {
        return b.published_at.localeCompare(a.published_at);
      }
      return (b.created_at || "").localeCompare(a.created_at || "");
    });
  } else if (sortBy === "upvotes") {
    copy.sort((a, b) => b.upvotes - a.upvotes || b.relevance_score - a.relevance_score);
  } else {
    copy.sort(
      (a, b) =>
        b.relevance_score - a.relevance_score ||
        (b.published_at || "").localeCompare(a.published_at || "")
    );
  }
  return copy;
}

const SUBSCORE_LABELS: Record<string, string> = {
  topic_fit: "方向契合",
  novelty: "方法创新",
  experimental_rigor: "实验严谨",
  reproducibility_openness: "开源复现",
  impact_generalization: "泛化影响",
  technical_depth_clarity: "技术深度",
};

class MascotErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { hasError: boolean; resetKey: number }
> {
  state = { hasError: false, resetKey: 0 };
  private handleSummon = () => {
    if (this.state.hasError) {
      try {
        window.localStorage.removeItem("paperflow_research_mascot_v1");
      } catch {}
      this.setState((s) => ({ hasError: false, resetKey: s.resetKey + 1 }));
    }
  };
  componentDidMount() {
    window.addEventListener("paperflow:summon-mascot", this.handleSummon);
  }
  componentWillUnmount() {
    window.removeEventListener("paperflow:summon-mascot", this.handleSummon);
  }
  static getDerivedStateFromError() {
    return { hasError: true };
  }
  componentDidCatch(err: Error) {
    console.error("ResearchMascot error:", err);
    try {
      window.localStorage.removeItem("paperflow_research_mascot_v1");
    } catch {}
  }
  render() {
    if (this.state.hasError) {
      return (
        <button
          type="button"
          className="pf-mascot-tucked-pill"
          style={{ position: "fixed", right: 184, bottom: 20, zIndex: 40 }}
          onClick={() => this.setState((s) => ({ hasError: false, resetKey: s.resetKey + 1 }))}
        >
          恢复小宠物
        </button>
      );
    }
    return <React.Fragment key={this.state.resetKey}>{this.props.children}</React.Fragment>;
  }
}

export default function App() {
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const saved = localStorage.getItem("paperflow_theme");
    return saved === "dark" ? "dark" : "light";
  });

  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [queue, setQueue] = useState<QueueStatus | null>(null);
  const [petEnabled, setPetEnabled] = useState<boolean>(() => {
    try {
      const saved = localStorage.getItem("paperflow_pet_enabled");
      return saved === null ? true : saved === "true";
    } catch {
      return true;
    }
  });
  const [onboardingOpen, setOnboardingOpen] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    return new URLSearchParams(window.location.search).get("onboarding") === "1";
  });
  const [onboardingFirstRun, setOnboardingFirstRun] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    return new URLSearchParams(window.location.search).get("onboarding") === "1";
  });

  const aiDisplayName = health?.llm?.display_name || "AI";
  const aiShortLabel = health?.llm?.short_label || "AI";
  const aiHeavyLabel = health?.llm?.heavy_label || "深度推理";
  const aiConfigured =
    health?.llm?.configured ?? (health ? health.llm_provider !== "heuristic" : true);

  const [smartView, setSmartView] = useState<SmartView>("all");
  const [sourceFilter, setSourceFilter] = useState<string>("all");
  const [sourceGroup, setSourceGroup] = useState<"all" | SourceGroup>("all");
  const [expandedCats, setExpandedCats] = useState<Record<string, boolean>>(() => {
    try {
      const raw = localStorage.getItem("paperflow_expanded_cats_v2");
      return raw ? (JSON.parse(raw) as Record<string, boolean>) : {};
    } catch {
      return {};
    }
  });
  const [expandedMoreCats, setExpandedMoreCats] = useState<Record<string, boolean>>({});
  const [rescoringItemId, setRescoringItemId] = useState<string | null>(null);
  const [sortBy, setSortBy] = useState<"score" | "published" | "upvotes">("published");

  const [items, setItems] = useState<ResearchItem[]>([]);
  const [selected, setSelected] = useState<ResearchItem | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [isSearchActive, setIsSearchActive] = useState(false);

  const [quickNotes, setQuickNotes] = useState("");
  const [notesSaved, setNotesSaved] = useState(false);

  // Modals & floating ergonomic Ask AI drawer
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [watchlistOpen, setWatchlistOpen] = useState(false);
  const [focusOpen, setFocusOpen] = useState(false);
  const [focusInitialTab, setFocusInitialTab] = useState<FocusModalTab>("proposals");
  const [bannerSnoozed, setBannerSnoozed] = useState(false);
  const [addUrlInput, setAddUrlInput] = useState("");
  const [addDeepRead, setAddDeepRead] = useState(false);

  const [askOpen, setAskOpen] = useState(false);
  const [askScope, setAskScope] = useState<"library" | "paper">("library");
  const [askInput, setAskInput] = useState("");
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([]);
  const [askBusy, setAskBusy] = useState(false);

  const [busyMsg, setBusyMsg] = useState("");
  const [toast, setToast] = useState<{ text: string; kind?: "ok" | "err" } | null>(null);

  const searchInputRef = useRef<HTMLInputElement>(null);
  const chatInputRef = useRef<HTMLTextAreaElement>(null);
  const chatScrollRef = useRef<HTMLDivElement>(null);
  const prevQueueCompletedRef = useRef<number>(-1);
  const prevActiveIdRef = useRef<string | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  const onboardingCheckedRef = useRef<boolean>(false);
  const lastHealthSigRef = useRef<string>("");
  const lastSyncCheckAtRef = useRef<number>(0);
  const toastTimerRef = useRef<number | null>(null);

  const smartViewRef = useRef(smartView);
  smartViewRef.current = smartView;
  const sourceFilterRef = useRef(sourceFilter);
  sourceFilterRef.current = sourceFilter;
  const sourceGroupRef = useRef(sourceGroup);
  sourceGroupRef.current = sourceGroup;
  const sortByRef = useRef(sortBy);
  sortByRef.current = sortBy;
  const searchQueryRef = useRef(searchQuery);
  searchQueryRef.current = searchQuery;
  const isSearchActiveRef = useRef(isSearchActive);
  isSearchActiveRef.current = isSearchActive;
  const busyMsgRef = useRef(busyMsg);
  busyMsgRef.current = busyMsg;

  useEffect(() => {
    selectedIdRef.current = selected?.id ?? null;
  }, [selected?.id]);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("paperflow_theme", theme);
  }, [theme]);

  useEffect(() => {
    try {
      localStorage.setItem("paperflow_pet_enabled", String(petEnabled));
    } catch {
      // ignore storage errors
    }
  }, [petEnabled]);

  useEffect(() => {
    if (!health) return;
    if (typeof health.app_settings?.pet_enabled === "boolean") {
      setPetEnabled(health.app_settings.pet_enabled);
    }
    if (!onboardingCheckedRef.current) {
      onboardingCheckedRef.current = true;
      const forceQuery =
        typeof window !== "undefined" &&
        new URLSearchParams(window.location.search).get("onboarding") === "1";
      if (forceQuery || health.app_settings?.onboarding_completed === false) {
        setOnboardingFirstRun(true);
        setOnboardingOpen(true);
      }
    }
  }, [health]);

  const notify = useCallback((text: string, kind: "ok" | "err" = "ok") => {
    setToast({ text, kind });
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      toastTimerRef.current = null;
      setToast(null);
    }, 4000);
  }, []);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
      }
    };
  }, []);

  const computeHealthSignature = (h: HealthInfo): string =>
    [
      h.stats.total_items,
      h.stats.deep_summarized,
      h.stats.unread,
      h.stats.starred,
      h.interests?.pending_proposals_count ?? 0,
      h.interests?.latest_run_id ?? "",
      h.interests?.profile_version ?? 0,
      h.llm?.provider ?? h.llm_provider ?? "",
      h.stats.source_details?.length ?? Object.keys(h.stats.by_source || {}).length,
    ].join("|");

  const selectFullItem = async (summaryItem: ResearchItem) => {
    setSelected(summaryItem);
    setQuickNotes(summaryItem.quick_notes || "");
    setNotesSaved(false);
    try {
      const full = await api.getItem(summaryItem.id);
      if (selectedIdRef.current === full.id || !selectedIdRef.current) {
        setSelected(full);
        setQuickNotes(full.quick_notes || "");
      }
    } catch {
      // keep summaryItem if full fetch fails transiently
    }
  };

  const loadItems = async (opts?: { silent?: boolean }) => {
    const curView = smartViewRef.current;
    const curSource = sourceFilterRef.current;
    const curGroup = sourceGroupRef.current;
    const curSort = sortByRef.current;
    try {
      let list: ResearchItem[] = [];
      if (curView === "digest") {
        const res = await api.latestDigest(curSort);
        list = res.items;
        if (curSource !== "all") {
          list = list.filter((i) => i.source_name === curSource);
        } else if (curGroup !== "all") {
          list = list.filter(
            (i) => classifySourceGroupClient(i.source_name, i.source_type) === curGroup
          );
        }
        list = sortItemsClient(list, curSort);
      } else {
        const params: Record<string, string> = {
          sort_by: curSort,
          limit: "150",
        };
        if (curSource !== "all") {
          params.source_name = curSource;
        } else if (curGroup !== "all") {
          params.source_group = curGroup;
        }
        if (curView === "deep_read") params.recommendation = "deep_read";
        if (curView === "starred") params.read_status = "starred";
        if (curView === "unread") params.read_status = "unread";
        list = await api.items(params);
        if (curView === "summarized") {
          list = list.filter((i) => i.tier2_status === "done");
        }
      }
      setItems(list);
      setIsSearchActive(false);
      if (list.length > 0) {
        const curSelectedId = selectedIdRef.current;
        if (opts?.silent) {
          // Never interrupt a paper the user is currently reading
          if (!curSelectedId) {
            void selectFullItem(list[0]);
          }
        } else if (!curSelectedId || !list.some((x) => x.id === curSelectedId)) {
          void selectFullItem(list[0]);
        }
      }
    } catch (e) {
      if (!opts?.silent) {
        notify(`加载失败: ${(e as Error).message}`, "err");
      }
    }
  };

  const loadHealth = async (opts?: { refreshItemsOnChange?: boolean }) => {
    try {
      const fresh = await api.health();
      const nextSig = computeHealthSignature(fresh);
      const changed = Boolean(lastHealthSigRef.current && lastHealthSigRef.current !== nextSig);
      lastHealthSigRef.current = nextSig;
      setHealth(fresh);
      if (
        opts?.refreshItemsOnChange &&
        changed &&
        !isSearchActiveRef.current &&
        !searchQueryRef.current.trim()
      ) {
        void loadItems({ silent: true });
      }
    } catch (e) {
      if (!opts?.refreshItemsOnChange) {
        console.error(e);
      }
    }
  };

  const handleOnboardingClose = useCallback(() => {
    setOnboardingOpen(false);
  }, []);

  const handleOnboardingSettingsChanged = useCallback((next?: Partial<AppSettingsSummary>) => {
    if (typeof next?.pet_enabled === "boolean") {
      setPetEnabled(next.pet_enabled);
    }
    void loadHealthRef.current();
  }, []);

  const loadHealthRef = useRef(loadHealth);
  loadHealthRef.current = loadHealth;

  useEffect(() => {
    lastSyncCheckAtRef.current = Date.now();
    void loadHealth();
  }, []);

  // Silent background auto-refresh on tab focus / visibility return & every 3 minutes
  useEffect(() => {
    const DEBOUNCE_MS = 25_000;
    const POLL_MS = 180_000;

    const checkForUpdates = () => {
      if (document.hidden || Boolean(busyMsgRef.current)) return;
      const now = Date.now();
      if (now - lastSyncCheckAtRef.current < DEBOUNCE_MS) return;
      lastSyncCheckAtRef.current = now;
      void loadHealthRef.current({ refreshItemsOnChange: true });
    };

    const onVisibilityChange = () => {
      if (!document.hidden) checkForUpdates();
    };
    const onWindowFocus = () => {
      checkForUpdates();
    };

    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("focus", onWindowFocus);
    const intervalId = window.setInterval(checkForUpdates, POLL_MS);

    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("focus", onWindowFocus);
      window.clearInterval(intervalId);
    };
  }, []);

  // Notify once when weekly topic discovery produces a new run with pending proposals
  useEffect(() => {
    const runId = health?.interests?.latest_run_id;
    const pending = health?.interests?.pending_proposals_count ?? 0;
    if (!runId || pending <= 0) return;
    try {
      const seen = localStorage.getItem("paperflow_seen_topic_run");
      if (seen !== runId) {
        localStorage.setItem("paperflow_seen_topic_run", runId);
        notify(`本周研究雷达发现 ${pending} 个新方向，可点击审阅更新关注范围`);
      }
    } catch {
      // ignore storage errors
    }
  }, [health?.interests?.latest_run_id, health?.interests?.pending_proposals_count]);

  const openFocusModal = (tab: FocusModalTab = "proposals") => {
    setFocusInitialTab(tab);
    setFocusOpen(true);
  };

  useEffect(() => {
    if (!searchQuery.trim()) {
      void loadItems();
    }
  }, [smartView, sourceFilter, sourceGroup, sortBy]);

  // Smart background polling for Auto Deep-Read + Diagram Queue
  useEffect(() => {
    let timer: number | undefined;
    let cancelled = false;

    const poll = async () => {
      if (cancelled || document.hidden) {
        timer = window.setTimeout(poll, 8000);
        return;
      }
      try {
        const q = await api.queueStatus();
        if (cancelled) return;
        setQueue(q);

        const prevDone = prevQueueCompletedRef.current;
        const prevActive = prevActiveIdRef.current;
        const curActive = q.active_item?.item_id ?? null;

        if (prevDone >= 0 && (q.completed_count > prevDone || (prevActive && prevActive !== curActive))) {
          const refreshId = prevActive || selectedIdRef.current;
          void loadHealth();
          if (refreshId) {
            try {
              const refreshed = await api.getItem(refreshId);
              setItems((prev) => prev.map((it) => (it.id === refreshed.id ? { ...refreshed, diagram_svg: "" } : it)));
              if (selectedIdRef.current === refreshed.id) {
                setSelected(refreshed);
              }
            } catch {
              // ignore transient refresh failure
            }
          }
        }
        prevQueueCompletedRef.current = q.completed_count;
        prevActiveIdRef.current = curActive;

        const nextMs = q.state === "running" || q.pending_count > 0 ? 5000 : 18000;
        timer = window.setTimeout(poll, nextMs);
      } catch {
        timer = window.setTimeout(poll, 15000);
      }
    };

    void poll();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, []);

  // Global macOS-style shortcuts: Cmd+K search, Cmd+J Ask AI, Cmd+S save notes, Esc close
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        searchInputRef.current?.focus();
      } else if (mod && e.key.toLowerCase() === "j") {
        e.preventDefault();
        setAskOpen((prev) => {
          const next = !prev;
          if (next) setTimeout(() => chatInputRef.current?.focus(), 120);
          return next;
        });
      } else if (mod && e.key.toLowerCase() === "s" && selected) {
        e.preventDefault();
        void handleSaveNotes();
      } else if (e.key === "Escape") {
        if (onboardingOpen) setOnboardingOpen(false);
        else if (focusOpen) setFocusOpen(false);
        else if (watchlistOpen) setWatchlistOpen(false);
        else if (addModalOpen) setAddModalOpen(false);
        else if (askOpen) setAskOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selected, quickNotes, onboardingOpen, addModalOpen, watchlistOpen, focusOpen, askOpen]);

  // Listen for native desktop menu/tray "Preferences (Ctrl+,)" event
  useEffect(() => {
    const onOpenSettings = () => {
      setOnboardingFirstRun(false);
      setOnboardingOpen(true);
    };
    window.addEventListener("paperflow:open-settings", onOpenSettings);
    return () => window.removeEventListener("paperflow:open-settings", onOpenSettings);
  }, []);

  useEffect(() => {
    if (chatScrollRef.current) {
      chatScrollRef.current.scrollTop = chatScrollRef.current.scrollHeight;
    }
  }, [chatMessages, askBusy]);

  const jumpToItemId = async (itemId: string) => {
    try {
      const fetched = await api.getItem(itemId);
      setSelected(fetched);
      setQuickNotes(fetched.quick_notes || "");
      setNotesSaved(false);
    } catch (e) {
      notify(`无法打开文献: ${(e as Error).message}`, "err");
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    const q = searchQuery.trim();
    if (!q) {
      void loadItems();
      return;
    }
    setBusyMsg("混合检索中...");
    try {
      const hits = await api.search(q);
      const found = hits.map((h) => h.item).filter(Boolean) as ResearchItem[];
      setItems(found);
      setIsSearchActive(true);
      if (found[0]) void selectFullItem(found[0]);
      notify(`混合检索命中 ${found.length} 篇`);
    } catch (err) {
      notify(`检索失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyMsg("");
    }
  };

  const handleIngest = async () => {
    setBusyMsg("正在同步 arXiv / HF / 自迭代关注源...");
    try {
      const res = await api.runIngest();
      await loadHealth();
      await loadItems();
      setQueue(await api.queueStatus());
      notify(`同步完成：新增 ${res.new_items ?? 0} 篇文献`);
    } catch (err) {
      notify(`同步失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyMsg("");
    }
  };

  const handleRescore = async () => {
    setBusyMsg(`${aiDisplayName} 正在批量生成中文速览与 6 维机器人评分（最新 16 篇）...`);
    try {
      const res = await api.rescore(16, "published");
      await loadHealth();
      await loadItems();
      if (selected) void jumpToItemId(selected.id);
      notify(`已按 paper-scoring 标准更新 ${res.updated}/${res.requested} 篇`);
    } catch (err) {
      notify(`重算失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyMsg("");
    }
  };

  const handleRescoreSingle = async (itemId: string) => {
    if (rescoringItemId) return;
    setRescoringItemId(itemId);
    try {
      const updated = await api.rescoreItem(itemId);
      setSelected((cur) => (cur?.id === updated.id ? updated : cur));
      setItems((prev) =>
        prev.map((it) => (it.id === updated.id ? { ...updated, diagram_svg: "" } : it))
      );
      await loadHealth();
      notify(`已生成中文速览与 6 维评分（${updated.relevance_score.toFixed(1)}）`);
    } catch (err) {
      notify(`AI 评分失败: ${(err as Error).message}`, "err");
    } finally {
      setRescoringItemId(null);
    }
  };

  const handleAddUrl = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!addUrlInput.trim()) return;
    setBusyMsg(addDeepRead ? "正在收录链接并启动按需精读..." : "正在收录链接...");
    try {
      const item = await api.addUrl(addUrlInput.trim(), addDeepRead);
      setAddUrlInput("");
      setAddModalOpen(false);
      await loadHealth();
      await loadItems();
      void selectFullItem(item);
      setQueue(await api.queueStatus());
      notify(`已收录：${item.title}`);
    } catch (err) {
      notify(`收录失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyMsg("");
    }
  };

  const handleDeepRead = async (heavy = false) => {
    if (!selected) return;
    try {
      await api.deepRead(selected.id, heavy, true);
      setQueue(await api.queueStatus());
      notify(heavy ? `已启动 ${aiHeavyLabel} · 深度精读` : `已启动 ${aiDisplayName} 精读与架构图生成`);
    } catch (err) {
      notify(`精读启动失败: ${(err as Error).message}`, "err");
    }
  };

  const handleGenerateDiagram = async (style: DiagramStyle, options?: { force?: boolean }) => {
    if (!selected) return;
    const targetId = selected.id;
    try {
      const updated = await api.generateDiagram(targetId, style, {
        force: options?.force ?? false,
        tier: selected.tier2_status === "done" ? "tier2" : "tier1",
      });
      setSelected((cur) => (cur?.id === targetId ? updated : cur));
      setItems((prev) =>
        prev.map((it) => (it.id === updated.id ? { ...updated, diagram_svg: "" } : it))
      );
      await loadHealth();
      notify(
        options?.force
          ? `已重绘 ${style === "paper-figure" ? "学术框架图" : "笔记手绘图"}`
          : `已切换至 ${style === "paper-figure" ? "学术框架图" : "笔记手绘图"}`
      );
    } catch (err) {
      notify(`图解生成失败: ${(err as Error).message}`, "err");
      throw err;
    }
  };

  const handleSaveNotes = async (newStatus?: ResearchItem["read_status"]) => {
    if (!selected) return;
    try {
      const updated = await api.patchItem(selected.id, {
        quick_notes: quickNotes,
        ...(newStatus ? { read_status: newStatus } : {}),
      });
      setSelected(updated);
      setItems((prev) =>
        prev.map((it) => (it.id === updated.id ? { ...updated, diagram_svg: "" } : it))
      );
      setNotesSaved(true);
      await loadHealth();
      window.setTimeout(() => setNotesSaved(false), 2200);
    } catch (err) {
      notify(`保存失败: ${(err as Error).message}`, "err");
    }
  };

  const handleToggleStar = () => {
    if (!selected) return;
    const next = selected.read_status === "starred" ? "read" : "starred";
    void handleSaveNotes(next);
  };

  const handleExport = async (target: "obsidian" | "notion") => {
    if (!selected) return;
    setBusyMsg(`正在导出到 ${target === "obsidian" ? "Obsidian" : "Notion"}...`);
    try {
      const res = await api.exportNote(selected.id, target);
      if (target === "obsidian" && res.obsidian_uri) {
        notify(`已写入 Obsidian: ${res.obsidian_rel_path}`);
        window.open(res.obsidian_uri, "_blank");
      } else if (target === "notion" && res.notion_url) {
        notify("已同步至 Notion 数据库");
        setSelected({ ...selected, notion_url: res.notion_url });
        window.open(res.notion_url, "_blank");
      }
    } catch (err) {
      notify(`导出失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyMsg("");
    }
  };

  const sendAskQuestion = async (overrideText?: string) => {
    const q = (overrideText ?? askInput).trim();
    if (!q || askBusy) return;
    const activeScope = askScope === "paper" && !selected ? "library" : askScope;

    const userMsg: ChatMessage = {
      id: `u_${Date.now()}`,
      role: "user",
      content: q,
      scope: activeScope,
    };
    const historyPayload = chatMessages.slice(-6).map((m) => ({
      role: m.role,
      content: m.content,
    }));

    setChatMessages((prev) => [...prev, userMsg]);
    setAskInput("");
    setAskBusy(true);

    try {
      const res = await api.ask({
        question: q,
        scope: activeScope,
        item_id: activeScope === "paper" ? selected?.id : undefined,
        history: historyPayload,
      });
      setChatMessages((prev) => [
        ...prev,
        {
          id: `a_${Date.now()}`,
          role: "assistant",
          content: res.answer,
          scope: res.scope,
          sources: res.sources,
        },
      ]);
    } catch (err) {
      setChatMessages((prev) => [
        ...prev,
        {
          id: `e_${Date.now()}`,
          role: "assistant",
          content: `请求失败：${(err as Error).message}`,
          scope: activeScope,
        },
      ]);
    } finally {
      setAskBusy(false);
    }
  };

  const deepSummaryHtml = useMemo(
    () => (selected?.deep_summary_md ? renderMarkdownWithMath(selected.deep_summary_md) : ""),
    [selected?.deep_summary_md]
  );

  const sourceCategories = useMemo(() => {
    const pinnedSet = new Set(health?.watchlist?.pinned_ids || []);
    const details: SourceDetail[] =
      health?.stats.source_details && health.stats.source_details.length > 0
        ? health.stats.source_details
        : Object.entries(health?.stats.by_source || {}).map(([name, count]) => ({
            name,
            source_type: name === "arxiv" || name === "huggingface" ? "paper" : "blog",
            group: classifySourceGroupClient(name),
            count,
            unread: 0,
            avg_score: 0,
            latest_published_at: "",
          }));

    const byGroup = new Map<SourceGroup, SourceDetail[]>();
    for (const d of details) {
      const list = byGroup.get(d.group) || [];
      list.push(d);
      byGroup.set(d.group, list);
    }

    return SOURCE_GROUP_META.map((cat) => {
      const rawChildren = byGroup.get(cat.id) || [];
      // Rank inside each category by: recency (latest_published_at) -> pinned -> signal quality (avg_score) -> volume
      const children = [...rawChildren].sort((a, b) => {
        const aDay = (a.latest_published_at || "").slice(0, 10);
        const bDay = (b.latest_published_at || "").slice(0, 10);
        if (aDay !== bDay) return bDay.localeCompare(aDay);
        const aPin = pinnedSet.has(a.name) ? 1 : 0;
        const bPin = pinnedSet.has(b.name) ? 1 : 0;
        if (aPin !== bPin) return bPin - aPin;
        if (b.avg_score !== a.avg_score) return b.avg_score - a.avg_score;
        return b.count - a.count;
      });
      const totalCount = children.reduce((sum, c) => sum + c.count, 0);
      return {
        ...cat,
        children,
        totalCount,
      };
    });
  }, [health?.stats.source_details, health?.stats.by_source, health?.watchlist?.pinned_ids]);

  const toggleCatExpand = (catId: SourceGroup) => {
    setExpandedCats((prev) => {
      const next = { ...prev, [catId]: !prev[catId] };
      try {
        localStorage.setItem("paperflow_expanded_cats_v2", JSON.stringify(next));
      } catch {
        // ignore storage errors
      }
      return next;
    });
  };

  const queuePosOfSelected = useMemo(() => {
    if (!selected || !queue) return null;
    const idx = queue.queued_ids.indexOf(selected.id);
    return idx >= 0 ? idx + 1 : null;
  }, [selected, queue]);

  const isSelectedActiveInQueue = Boolean(selected && queue?.active_item?.item_id === selected.id);

  const starterPrompts =
    askScope === "paper" && selected
      ? [
          "用通俗语言拆解这篇的核心方法与关键创新点",
          "这篇在实验和真实机器人/泛化边界上有哪些局限性？",
          "如果要单卡 RTX 3090 复现或借鉴，最核心可复用的模块是什么？",
        ]
      : [
          "对比库里近期 VLA 和双臂灵巧操作论文的核心路线差异",
          "总结 Physical Intelligence 系列（π0 / π0.5 / π*0.6）的演进脉络",
          "最近在 World Model 和 Sim-to-Real 方向有哪些值得精读的新工作？",
        ];

  const mascotMood: "idle" | "thinking" | "happy" | "curious" | "reading" =
    askBusy || Boolean(queue?.active_item) || Boolean(busyMsg)
      ? "thinking"
      : toast?.kind === "ok" && Boolean(toast.text)
        ? "happy"
        : askOpen
          ? "curious"
          : selected
            ? "reading"
            : "idle";

  const mascotStatusLabel = askBusy
    ? `${aiDisplayName} 思考中...`
    : queue?.active_item
      ? queue.active_item.stage === "diagram"
        ? "绘制架构图中..."
        : "深度精读中..."
      : busyMsg
        ? "处理中..."
        : undefined;

  return (
    <div className="pf-app">
      {/* Column 1: Apple macOS Translucent Sidebar */}
      <aside className="pf-sidebar">
        <div className="pf-brand-row">
          <div className="pf-brand">
            <BrandLogo theme={theme} size={26} />
          </div>
          <div className="pf-brand-actions">
            {petEnabled && (
              <button
                type="button"
                className="pf-theme-toggle"
                data-mascot-summon="true"
                onClick={() => window.dispatchEvent(new CustomEvent("paperflow:summon-mascot"))}
                aria-label="召唤或设置桌面小宠物"
                title="召唤 / 重置桌面小宠物"
              >
                <Smile size={14} strokeWidth={1.9} />
              </button>
            )}
            <button
              type="button"
              className={`pf-theme-toggle pf-settings-btn ${health && !aiConfigured ? "needs-setup" : ""}`}
              onClick={() => {
                setOnboardingFirstRun(false);
                setOnboardingOpen(true);
              }}
              aria-label="打开偏好设置与模型接入"
              title={
                aiConfigured
                  ? `偏好设置与模型接入（当前：${aiDisplayName}）`
                  : "偏好设置与模型接入（点击连接 AI 模型）"
              }
            >
              <Settings size={14} strokeWidth={1.9} />
              {health && !aiConfigured && <span className="pf-settings-dot" aria-hidden="true" />}
            </button>
            <button
              type="button"
              className="pf-theme-toggle"
              onClick={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
              aria-label={theme === "light" ? "切换深色外观" : "切换浅色外观"}
              title={theme === "light" ? "切换深色外观" : "切换浅色外观"}
            >
              {theme === "light" ? <Moon size={14} strokeWidth={1.9} /> : <Sun size={14} strokeWidth={1.9} />}
            </button>
          </div>
        </div>

        <nav className="pf-nav-section">
          <div className="pf-nav-label">智能视图</div>
          {(
            [
              { id: "all", label: "全部文献", icon: Layers, count: health?.stats.total_items },
              { id: "digest", label: "今日精选", icon: Flame },
              { id: "deep_read", label: "强烈推荐", icon: Sparkles },
              { id: "summarized", label: "已完成精读", icon: BookMarked, count: health?.stats.deep_summarized },
              { id: "starred", label: "星标收藏", icon: Star, count: health?.stats.starred },
              { id: "unread", label: "未读", icon: Inbox, count: health?.stats.unread },
            ] as const
          ).map((v) => {
            const Icon = v.icon;
            const active =
              smartView === v.id && sourceFilter === "all" && sourceGroup === "all" && !isSearchActive;
            return (
              <button
                key={v.id}
                className={`pf-nav-item ${active ? "active" : ""}`}
                onClick={() => {
                  setSmartView(v.id);
                  setSourceFilter("all");
                  setSourceGroup("all");
                  setSearchQuery("");
                }}
              >
                <Icon size={15} strokeWidth={1.9} />
                <span className="pf-nav-title">{v.label}</span>
                {"count" in v && v.count !== undefined && (
                  <span className="pf-nav-count">{v.count}</span>
                )}
              </button>
            );
          })}
        </nav>

        <div className="pf-focus-nav-wrap">
          <button
            type="button"
            className={`pf-focus-nav-btn ${(health?.interests?.pending_proposals_count ?? 0) > 0 ? "has-pending" : ""}`}
            onClick={() =>
              openFocusModal(
                (health?.interests?.pending_proposals_count ?? 0) > 0 ? "proposals" : "profile"
              )
            }
            title="管理关注方向、语义屏蔽规则与每周前沿雷达推送"
          >
            <Compass size={14} strokeWidth={1.9} />
            <span className="pf-nav-title">关注方向</span>
            {(health?.interests?.pending_proposals_count ?? 0) > 0 ? (
              <span className="pf-focus-nav-badge">
                {health?.interests?.pending_proposals_count} 新
              </span>
            ) : (
              <span className="pf-nav-count">
                {health?.interests?.active_topics_count ?? 0} 项
              </span>
            )}
          </button>
        </div>

        <nav className="pf-nav-section pf-nav-scroll" aria-label="订阅频道分类">
          <div className="pf-nav-label-row">
            <span className="pf-nav-label">订阅频道</span>
            <button
              type="button"
              className="pf-nav-manage-btn"
              onClick={() => setWatchlistOpen(true)}
              title="管理自迭代关注列表 (Blogs / GitHub / X)"
            >
              <Radar size={12} />
              <span>{health?.watchlist?.active ?? 0} 源</span>
            </button>
          </div>

          {sourceCategories.map((cat) => {
            const hasSubFeeds = Boolean(cat.expandable && cat.children.length > 0);
            const isExpanded = Boolean(expandedCats[cat.id]);
            const isGroupActive =
              (sourceGroup === cat.id && sourceFilter === "all" && !isSearchActive) ||
              (!cat.expandable && sourceFilter === cat.id && !isSearchActive);
            const showAll = Boolean(expandedMoreCats[cat.id]);
            const visibleChildren = showAll ? cat.children : cat.children.slice(0, 6);
            const hiddenCount = Math.max(0, cat.children.length - visibleChildren.length);
            const CatIcon =
              cat.id === "arxiv"
                ? FileText
                : cat.id === "x"
                  ? Radio
                  : cat.id === "huggingface"
                    ? Sparkles
                    : cat.id === "github"
                      ? Code2
                      : cat.id === "blog"
                        ? Globe
                        : Bookmark;

            return (
              <div key={cat.id} className="pf-cat-group">
                <div className={`pf-cat-row ${isGroupActive ? "active" : ""}`}>
                  {hasSubFeeds ? (
                    <button
                      type="button"
                      className={`pf-cat-chevron ${isExpanded ? "" : "collapsed"}`}
                      onClick={() => toggleCatExpand(cat.id)}
                      aria-label={`${isExpanded ? "折叠" : "展开"}${cat.label}`}
                      aria-expanded={isExpanded}
                    >
                      <ChevronRight size={12} strokeWidth={2.2} />
                    </button>
                  ) : (
                    <span className="pf-cat-chevron-spacer" aria-hidden="true" />
                  )}
                  <button
                    type="button"
                    className="pf-cat-btn"
                    onClick={() => {
                      setSmartView("all");
                      setSourceFilter("all");
                      setSourceGroup(cat.id);
                      setSearchQuery("");
                    }}
                  >
                    <CatIcon size={14} strokeWidth={1.9} />
                    <span className="pf-nav-title">{cat.label}</span>
                    <span className="pf-nav-count">{cat.totalCount}</span>
                  </button>
                </div>

                {hasSubFeeds && isExpanded && visibleChildren.length > 0 && (
                  <div className="pf-cat-children">
                    {visibleChildren.map((src) => {
                      const meta = sourceMeta(src.name);
                      const active = sourceFilter === src.name && !isSearchActive;
                      const latestDay = formatCardDate(src.latest_published_at);
                      return (
                        <button
                          key={src.name}
                          type="button"
                          className={`pf-nav-item pf-nav-subitem ${active ? "active" : ""}`}
                          title={
                            latestDay
                              ? `${meta.label} · 最近更新 ${latestDay} · 均分 ${src.avg_score.toFixed(1)}`
                              : meta.label
                          }
                          onClick={() => {
                            setSmartView("all");
                            setSourceGroup("all");
                            setSourceFilter(src.name);
                            setSearchQuery("");
                          }}
                        >
                          <span className="pf-src-dot small" style={{ background: meta.color }} />
                          <span className="pf-nav-title">{meta.label}</span>
                          <span className="pf-nav-count">{src.count}</span>
                        </button>
                      );
                    })}
                    {hiddenCount > 0 && (
                      <button
                        type="button"
                        className="pf-cat-more-btn"
                        onClick={() =>
                          setExpandedMoreCats((prev) => ({ ...prev, [cat.id]: true }))
                        }
                      >
                        展开其余 {hiddenCount} 个子源
                      </button>
                    )}
                    {showAll && cat.children.length > 6 && (
                      <button
                        type="button"
                        className="pf-cat-more-btn"
                        onClick={() =>
                          setExpandedMoreCats((prev) => ({ ...prev, [cat.id]: false }))
                        }
                      >
                        收起
                      </button>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </nav>

        {/* Quiet On-Demand Active Job Pill (Only visible while an on-demand deep read is running) */}
        {queue?.active_item && (
          <button
            type="button"
            className="pf-active-job-pill"
            onClick={() => void jumpToItemId(queue.active_item!.item_id)}
            title={`查看正在处理的文献：${queue.active_item.title}`}
          >
            <Loader2 size={13} className="spin pf-active-job-spinner" />
            <span className="pf-active-job-title">{queue.active_item.title}</span>
            <span className="pf-active-job-meta">
              {queue.active_item.stage === "diagram" ? "绘图" : "精读"} ·{" "}
              {Math.round(queue.active_item.elapsed_sec)}s
              {queue.pending_count > 1 ? ` (+${queue.pending_count - 1})` : ""}
            </span>
          </button>
        )}

        {/* Subtle Active AI Engine Pill */}
        {health && (
          <button
            type="button"
            className={`pf-model-pill ${aiConfigured ? "" : "unconfigured"}`}
            onClick={() => {
              setOnboardingFirstRun(false);
              setOnboardingOpen(true);
            }}
            title={
              aiConfigured
                ? `当前 AI 模型：${aiDisplayName}（点击切换或配置）`
                : "尚未接入 AI 模型，点击前往配置"
            }
          >
            <span className={`pf-model-pill-dot ${aiConfigured ? "ok" : "warn"}`} aria-hidden="true" />
            <span className="pf-model-pill-label">
              {aiConfigured ? aiDisplayName : "未连接 AI 模型"}
            </span>
            <span className="pf-model-pill-action">{aiConfigured ? "设置" : "去接入"}</span>
          </button>
        )}

        <div className="pf-sidebar-footer">
          <button
            type="button"
            className="pf-foot-btn primary"
            onClick={() => setAddModalOpen(true)}
          >
            <Plus size={14} strokeWidth={2.2} />
            <span>收录链接</span>
          </button>
          <div className="pf-foot-row">
            <button
              type="button"
              className="pf-foot-btn"
              onClick={handleIngest}
              disabled={Boolean(busyMsg)}
              title="抓取最新 arXiv / HF / 博客与 X 关注源"
            >
              <RefreshCw size={14} className={busyMsg ? "spin" : ""} />
              <span>同步</span>
            </button>
            <button
              type="button"
              className="pf-foot-btn"
              onClick={handleRescore}
              disabled={Boolean(busyMsg)}
              title={`按 paper-scoring 标准用 ${aiDisplayName} 重刷中文速览与评分`}
            >
              <Sparkles size={14} />
              <span>重评</span>
            </button>
          </div>
        </div>
      </aside>

      {/* Column 2: Paper Stream */}
      <section className="pf-list-col">
        <div className="pf-list-header">
          <form onSubmit={handleSearch} className="pf-search-box">
            <Search size={14} className="pf-search-icon" />
            <input
              ref={searchInputRef}
              placeholder="混合检索论文、博客或关键词..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
            {searchQuery ? (
              <button
                type="button"
                className="pf-clear-btn"
                aria-label="清空搜索"
                onClick={() => {
                  setSearchQuery("");
                  void loadItems();
                }}
              >
                <X size={13} />
              </button>
            ) : (
              <kbd className="pf-kbd">⌘K</kbd>
            )}
          </form>

          <div className="pf-sort-row">
            <div className="pf-segmented">
              {(
                [
                  { id: "published", label: "最新发布" },
                  { id: "score", label: "相关度" },
                  { id: "upvotes", label: "热度" },
                ] as const
              ).map((s) => (
                <button
                  key={s.id}
                  className={sortBy === s.id ? "active" : ""}
                  onClick={() => setSortBy(s.id)}
                >
                  {s.label}
                </button>
              ))}
            </div>
            <span className="pf-list-count">{items.length} 篇</span>
          </div>
        </div>

        <div className="pf-list-scroll">
          {(health?.interests?.pending_proposals_count ?? 0) > 0 && !bannerSnoozed && (
            <section className="pf-weekly-push-banner" aria-label="本周新方向推送">
              <div className="pf-weekly-push-top">
                <div className="pf-weekly-push-title">
                  <span className="pf-weekly-push-dot" aria-hidden="true" />
                  <span>
                    本周新方向推送 · {health?.interests?.pending_proposals_count} 项待选
                  </span>
                </div>
                <button
                  type="button"
                  className="pf-icon-btn pf-weekly-push-close"
                  aria-label="本次暂不提醒"
                  title="本次暂不提醒"
                  onClick={() => setBannerSnoozed(true)}
                >
                  <X size={13} />
                </button>
              </div>

              {(health?.interests?.top_pending_names?.length ?? 0) > 0 && (
                <div className="pf-weekly-push-chips">
                  {health!.interests!.top_pending_names.slice(0, 3).map((name) => (
                    <span key={name} className="pf-weekly-push-chip" title={name}>
                      {name}
                    </span>
                  ))}
                </div>
              )}

              <div className="pf-weekly-push-foot">
                <span className="pf-weekly-push-hint">勾选采纳后自动更新 arXiv / Blog / X 范围</span>
                <button
                  type="button"
                  className="pf-pill-btn ai pf-weekly-push-cta"
                  onClick={() => openFocusModal("proposals")}
                >
                  查看并选择
                </button>
              </div>
            </section>
          )}

          {items.map((item) => {
            const meta = sourceMeta(item.source_name);
            const isSelected = selected?.id === item.id;
            const isUnread = item.read_status === "unread";
            const isProcessing = queue?.active_item?.item_id === item.id;
            const isQueued = !isProcessing && queue?.queued_ids.includes(item.id);
            const cardSummary = (
              isPlaceholderTldr(item)
                ? item.abstract || item.tldr_zh.replace(/^\[待配置[^\]]+\]\s*/, "")
                : item.tldr_zh
            ).replace(/\s*\n+\s*/g, " ");
            const cardDate = formatCardDate(item.published_at);
            return (
              <article
                key={item.id}
                className={`pf-card ${isSelected ? "selected" : ""}`}
                onClick={() => void selectFullItem(item)}
              >
                <div className="pf-card-top">
                  <div className="pf-card-source">
                    {isUnread && <span className="pf-unread-dot" />}
                    <span className="pf-src-dot small" style={{ background: meta.color }} />
                    <span>{meta.label}</span>
                    {cardDate && (
                      <span className="pf-card-date" title={item.published_at}>
                        {cardDate}
                      </span>
                    )}
                  </div>
                  <div className="pf-card-badges">
                    {isProcessing && (
                      <span className="pf-chip accent" title={`${aiDisplayName} 正在精读`}>
                        <Loader2 size={10} className="spin" />
                      </span>
                    )}
                    {!isProcessing && isQueued && (
                      <span className="pf-chip muted-chip" title="已排入精读队列">
                        <Clock size={10} />
                      </span>
                    )}
                    {item.tier2_status === "done" && (
                      <span className="pf-chip accent" title="已完成深度精读">
                        <Sparkles size={10} />
                      </span>
                    )}
                    {item.read_status === "starred" && (
                      <Star size={12} fill="#f59e0b" color="#f59e0b" />
                    )}
                    {item.upvotes > 0 && <span className="pf-chip amber">▲ {item.upvotes}</span>}
                    <span className={`pf-score r-${item.recommendation}`}>
                      {item.relevance_score.toFixed(1)}
                    </span>
                  </div>
                </div>

                <h3 className="pf-card-title">{item.title}</h3>
                <p className="pf-card-tldr">{cardSummary}</p>

                {item.tags.length > 0 && (
                  <div className="pf-card-tags">
                    {item.tags.slice(0, 3).map((t) => (
                      <span key={t} className="pf-tag">
                        {t}
                      </span>
                    ))}
                  </div>
                )}
              </article>
            );
          })}
          {items.length === 0 && (
            <div className="pf-empty-list">暂无匹配文献，试试切换视图或点击左下角「同步」。</div>
          )}
        </div>
      </section>

      {/* Column 3: Apple Editorial Reading Workspace */}
      <main className="pf-reader-col">
        {selected ? (
          <>
            <header className="pf-reader-bar">
              <div className="pf-bar-left">
                <button
                  type="button"
                  className={`pf-icon-btn ${selected.read_status === "starred" ? "starred" : ""}`}
                  onClick={handleToggleStar}
                  aria-label={selected.read_status === "starred" ? "取消星标收藏" : "星标收藏"}
                  title="星标收藏"
                >
                  <Star
                    size={16}
                    fill={selected.read_status === "starred" ? "#f59e0b" : "none"}
                  />
                </button>
                <div className="pf-segmented compact">
                  {(
                    [
                      { id: "unread", label: "未读" },
                      { id: "reading", label: "精读中" },
                      { id: "read", label: "已读" },
                    ] as const
                  ).map((st) => (
                    <button
                      key={st.id}
                      className={selected.read_status === st.id ? "active" : ""}
                      onClick={() => void handleSaveNotes(st.id)}
                    >
                      {st.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="pf-bar-right">
                <a
                  className="pf-pill-btn"
                  href={selected.canonical_url}
                  target="_blank"
                  rel="noreferrer"
                >
                  <ExternalLink size={13} />
                  <span>原文</span>
                </a>
                {(selected.pdf_url || selected.related_pdf_url) && (
                  <a
                    className="pf-pill-btn"
                    href={selected.pdf_url || selected.related_pdf_url || "#"}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <FileText size={13} />
                    <span>PDF</span>
                  </a>
                )}
                {selected.github_urls[0] && (
                  <a
                    className="pf-pill-btn"
                    href={selected.github_urls[0]}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <Code2 size={13} />
                    <span>Code</span>
                  </a>
                )}

                <span className="pf-bar-sep" />

                <button className="pf-pill-btn" onClick={() => void handleExport("obsidian")}>
                  Obsidian
                </button>
                <button className="pf-pill-btn" onClick={() => void handleExport("notion")}>
                  {selected.notion_url ? "同步 Notion" : "Notion"}
                </button>

                <button
                  className="pf-pill-btn ai"
                  onClick={() => void handleDeepRead(false)}
                  disabled={isSelectedActiveInQueue}
                >
                  {isSelectedActiveInQueue ? (
                    <Loader2 size={13} className="spin" />
                  ) : (
                    <Sparkles size={13} />
                  )}
                  <span>
                    {isSelectedActiveInQueue
                      ? "精读中"
                      : selected.tier2_status === "done"
                        ? "重新精读"
                        : "AI 精读"}
                  </span>
                </button>
              </div>
            </header>

            <div className="pf-reader-scroll">
              <article className="pf-article">
                <div className="pf-article-meta">
                  <span
                    className="pf-src-pill"
                    style={{ borderColor: `${sourceMeta(selected.source_name).color}44` }}
                  >
                    <span
                      className="pf-src-dot small"
                      style={{ background: sourceMeta(selected.source_name).color }}
                    />
                    {sourceMeta(selected.source_name).label}
                  </span>
                  <span className={`pf-score r-${selected.recommendation}`}>
                    评分 {selected.relevance_score.toFixed(1)}
                    {selected.score_breakdown?.tier ? ` · ${selected.score_breakdown.tier.split("_")[0]}` : ""}
                  </span>
                  {formatFullDate(selected.published_at) && (
                    <span className="pf-meta-muted" title={selected.published_at}>
                      发布于 {formatFullDate(selected.published_at)}
                    </span>
                  )}
                  <span className="pf-meta-muted mono">{selected.id}</span>
                </div>

                <h1 className="pf-article-title">{selected.title}</h1>

                {selected.authors.length > 0 && (
                  <p className="pf-article-authors">
                    {selected.authors.slice(0, 10).join(" · ")}
                    {selected.authors.length > 10 ? ` 等 ${selected.authors.length} 位作者` : ""}
                  </p>
                )}

                {selected.tags.length > 0 && (
                  <div className="pf-article-tags">
                    {selected.tags.map((t) => (
                      <span key={t} className="pf-tag large">
                        {t}
                      </span>
                    ))}
                  </div>
                )}

                {/* AI Tier-1 Callout + Calibrated Robotics Sub-Score Grid */}
                {(() => {
                  const isPlaceholder = isPlaceholderTldr(selected);
                  const isScoringThis = rescoringItemId === selected.id;
                  const summaryBody = isPlaceholder
                    ? selected.abstract || selected.tldr_zh.replace(/^\[待配置[^\]]+\]\s*/, "")
                    : selected.tldr_zh;
                  return (
                    <section className={`pf-callout-ai ${isPlaceholder ? "is-placeholder" : ""}`}>
                      <div className="pf-callout-head-row">
                        <div className="pf-callout-head-left">
                          <Sparkles size={14} />
                          <span>
                            {isPlaceholder ? "原始摘要" : "速览要点 & 机器人多维评分"}
                          </span>
                          {isPlaceholder && (
                            <span className="pf-callout-status-tag">待 AI 评分</span>
                          )}
                        </div>
                        <button
                          type="button"
                          className="pf-callout-action-btn"
                          onClick={() => void handleRescoreSingle(selected.id)}
                          disabled={Boolean(rescoringItemId)}
                          title={`调用 ${aiDisplayName} 刷新正文/关联产物并按 paper-scoring 标准重评`}
                        >
                          {isScoringThis ? (
                            <Loader2 size={12} className="spin" />
                          ) : (
                            <RefreshCw size={12} />
                          )}
                          <span>
                            {isScoringThis
                              ? "评分中..."
                              : isPlaceholder
                                ? "生成中文速览与评分"
                                : "重评"}
                          </span>
                        </button>
                      </div>

                      <p className="pf-callout-body">{summaryBody}</p>

                      {!isPlaceholder && selected.why_it_matters && (
                        <p className="pf-callout-why">{selected.why_it_matters}</p>
                      )}

                      {selected.score_breakdown?.sub_scores &&
                        Object.keys(selected.score_breakdown.sub_scores).length > 0 && (
                          <div className="pf-rubric-grid">
                            {Object.entries(selected.score_breakdown.sub_scores).map(([k, v]) => (
                              <div key={k} className="pf-rubric-cell" title={v?.justification || ""}>
                                <div className="pf-rubric-top">
                                  <span>{SUBSCORE_LABELS[k] || k}</span>
                                  <strong>
                                    {typeof v?.score === "number" ? v.score.toFixed(1) : "-"}
                                  </strong>
                                </div>
                                <div className="pf-rubric-bar">
                                  <div
                                    className="pf-rubric-fill"
                                    style={{
                                      width: `${Math.min(100, ((v?.score || 0) / 10) * 100)}%`,
                                    }}
                                  />
                                </div>
                              </div>
                            ))}
                          </div>
                        )}

                      {selected.score_breakdown?.red_flags &&
                        selected.score_breakdown.red_flags.length > 0 && (
                          <div className="pf-flags-row">
                            {selected.score_breakdown.red_flags.map((rf, idx) => (
                              <span
                                key={rf.code + idx}
                                className={`pf-flag sev-${rf.severity}`}
                                title={rf.note}
                              >
                                <AlertTriangle size={11} />
                                <span>{rf.code}</span>
                              </span>
                            ))}
                          </div>
                        )}
                    </section>
                  );
                })()}

                {/* Visual Method Diagram Card (zsyggg/paper-craft-skills) */}
                <DiagramCard
                  itemId={selected.id}
                  title={selected.title}
                  svg={selected.diagram_svg}
                  style={selected.diagram_style || "paper-figure"}
                  status={
                    isSelectedActiveInQueue && queue?.active_item?.stage === "diagram"
                      ? "pending"
                      : selected.diagram_status || "none"
                  }
                  updatedAt={selected.diagram_updated_at}
                  theme={theme}
                  aiName={aiDisplayName}
                  onGenerate={handleGenerateDiagram}
                />

                {/* Tier-2 Deep Summary or On-Demand Deep-Read CTA */}
                {selected.deep_summary_md ? (
                  <section className="pf-sheet">
                    <div className="pf-sheet-head">
                      <h2>深度精读笔记</h2>
                      <span className="pf-chip accent">paper-summarizer Skill</span>
                    </div>
                    <div
                      className="pf-prose"
                      dangerouslySetInnerHTML={{ __html: deepSummaryHtml }}
                    />
                  </section>
                ) : (
                  <>
                    <section className="pf-deep-cta">
                      <div>
                        <h3>
                          {isSelectedActiveInQueue
                            ? `${aiDisplayName} 正在精读此文献（已耗时 ${Math.round(queue?.active_item?.elapsed_sec || 0)}s）...`
                            : queuePosOfSelected
                              ? `已排入精读队列（第 ${queuePosOfSelected} 位）`
                              : `按需生成 ${aiDisplayName} 深度精读卡`}
                        </h3>
                        <p>
                          精读已回归按需模式：点击右侧即可为当前文献生成结构化深度笔记与 <code>paper-craft-skills</code> 架构图，不会全量自动消耗额度。
                        </p>
                      </div>
                      <div className="pf-cta-actions">
                        <button
                          type="button"
                          className="pf-pill-btn ai"
                          onClick={() => void handleDeepRead(false)}
                          disabled={isSelectedActiveInQueue}
                        >
                          {isSelectedActiveInQueue ? (
                            <Loader2 size={14} className="spin" />
                          ) : (
                            <Sparkles size={14} />
                          )}
                          <span>
                            {isSelectedActiveInQueue ? "精读中..." : `AI 精读 (${aiShortLabel})`}
                          </span>
                        </button>
                        <button
                          type="button"
                          className="pf-pill-btn"
                          onClick={() => void handleDeepRead(true)}
                          disabled={isSelectedActiveInQueue}
                        >
                          <span>{aiHeavyLabel}</span>
                        </button>
                      </div>
                    </section>

                    {selected.abstract && (
                      <section className="pf-sheet">
                        <div className="pf-sheet-head">
                          <h2>摘要 / 正文节选</h2>
                        </div>
                        <p className="pf-abstract-text">{selected.abstract}</p>
                      </section>
                    )}
                  </>
                )}

                {/* Personal Quick Notes */}
                <section className="pf-sheet pf-notes-sheet">
                  <div className="pf-sheet-head">
                    <h2>随手笔记</h2>
                    <div className="pf-notes-meta">
                      {notesSaved && (
                        <span className="pf-saved-badge">
                          <Check size={13} /> 已保存
                        </span>
                      )}
                      {selected.notion_url && (
                        <a
                          className="pf-text-link"
                          href={selected.notion_url}
                          target="_blank"
                          rel="noreferrer"
                        >
                          打开 Notion 笔记 ↗
                        </a>
                      )}
                      <button className="pf-pill-btn" onClick={() => void handleSaveNotes()}>
                        保存 <kbd className="pf-kbd inline">⌘S</kbd>
                      </button>
                    </div>
                  </div>
                  <textarea
                    className="pf-notes-area"
                    rows={4}
                    placeholder="写下你的批注、实验复现想法、或后续准备展开的问题（⌘S 快速保存，也可一键带入 Obsidian / Notion）..."
                    value={quickNotes}
                    onChange={(e) => setQuickNotes(e.target.value)}
                  />
                </section>
              </article>
            </div>
          </>
        ) : (
          <div className="pf-empty-reader">
            <BookOpen size={36} strokeWidth={1.4} />
            <p>选择左侧一篇论文或研究博客开始阅读</p>
          </div>
        )}
      </main>

      {/* Interactive Open Mascot Studio Desktop/Web Companion */}
      {petEnabled && (
        <MascotErrorBoundary>
          <ResearchMascot
            mood={mascotMood}
            theme={theme}
            drawerOpen={askOpen}
            statusLabel={mascotStatusLabel}
          />
        </MascotErrorBoundary>
      )}

      {/* Ergonomic Bottom-Right Floating Ask AI Capsule */}
      {!askOpen && (
        <button
          type="button"
          className="pf-fab-ai"
          aria-label={`打开 ${aiDisplayName} 研究助手 (⌘J)`}
          onClick={() => {
            setAskOpen(true);
            setTimeout(() => chatInputRef.current?.focus(), 140);
          }}
        >
          <span className="pf-fab-glow">
            <Sparkles size={15} strokeWidth={2.1} />
          </span>
          <span className="pf-fab-label">Ask {aiShortLabel}</span>
          <kbd className="pf-kbd fab">⌘J</kbd>
        </button>
      )}

      {/* Ergonomic Slide-Over Multi-Turn Q&A Drawer */}
      <aside className={`pf-drawer ${askOpen ? "open" : ""}`}>
        <div className="pf-drawer-head">
          <div className="pf-drawer-title">
            <Sparkles size={16} className="pf-ai-icon" />
            <div>
              <strong>{aiDisplayName} 研究助手</strong>
              <span>
                {askScope === "paper" && selected
                  ? `聚焦当前：${selected.title.slice(0, 26)}...`
                  : `跨全库检索 · ${health?.chunks ?? 0} 个知识切片`}
              </span>
            </div>
          </div>
          <div className="pf-drawer-actions">
            {chatMessages.length > 0 && (
              <button
                type="button"
                className="pf-icon-btn"
                onClick={() => setChatMessages([])}
                aria-label="清空对话"
                title="清空对话"
              >
                <Trash2 size={15} />
              </button>
            )}
            <button
              type="button"
              className="pf-icon-btn"
              onClick={() => setAskOpen(false)}
              aria-label="关闭研究助手"
              title="关闭 (Esc)"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="pf-drawer-messages" ref={chatScrollRef}>
          {chatMessages.length === 0 ? (
            <div className="pf-drawer-empty">
              <div className="pf-drawer-hero">
                <Sparkles size={22} />
              </div>
              <h3>随时追问单篇细节，或跨论文综合对比</h3>
              <p>底部可随时切换「当前论文」或「全库跨论文 RAG」，回答附带可点击跳转的文献引用。</p>
              <div className="pf-starter-list">
                {starterPrompts.map((p) => (
                  <button key={p} className="pf-starter-chip" onClick={() => void sendAskQuestion(p)}>
                    {p}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            chatMessages.map((msg) => (
              <div key={msg.id} className={`pf-msg ${msg.role}`}>
                {msg.role === "assistant" ? (
                  <>
                    <div
                      className="pf-prose compact"
                      dangerouslySetInnerHTML={{ __html: renderMarkdownWithMath(msg.content) }}
                    />
                    {msg.sources && msg.sources.length > 0 && (
                      <div className="pf-msg-sources">
                        {msg.sources.slice(0, 5).map((src, idx) => (
                          <button
                            key={src.item_id + idx}
                            className="pf-cite-pill"
                            onClick={() => void jumpToItemId(src.item_id)}
                            title={src.title}
                          >
                            <span className="pf-cite-num">[{idx + 1}]</span>
                            <span className="pf-cite-title">{src.title}</span>
                          </button>
                        ))}
                      </div>
                    )}
                  </>
                ) : (
                  <p>{msg.content}</p>
                )}
              </div>
            ))
          )}
          {askBusy && (
            <div className="pf-msg assistant thinking">
              <span className="pf-pulse" />
              <span>{aiDisplayName} 思考与检索中...</span>
            </div>
          )}
        </div>

        <div className="pf-drawer-composer">
          <div className="pf-composer-scope">
            <div className="pf-segmented full">
              <button
                className={askScope === "paper" ? "active" : ""}
                disabled={!selected}
                onClick={() => setAskScope("paper")}
              >
                当前论文精问
              </button>
              <button
                className={askScope === "library" ? "active" : ""}
                onClick={() => setAskScope("library")}
              >
                全库跨论文 (RAG)
              </button>
            </div>
          </div>
          <div className="pf-composer-box">
            <textarea
              ref={chatInputRef}
              rows={2}
              placeholder={
                askScope === "paper" && selected
                  ? "针对当前这篇论文提问（Enter 发送，Shift+Enter 换行）..."
                  : "跨论文提问，例如对比多篇 VLA 方法（Enter 发送）..."
              }
              value={askInput}
              onChange={(e) => setAskInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void sendAskQuestion();
                }
              }}
            />
            <button
              type="button"
              className="pf-send-btn"
              onClick={() => void sendAskQuestion()}
              disabled={!askInput.trim() || askBusy}
              aria-label="发送问题"
              title="发送"
            >
              <ArrowUp size={16} strokeWidth={2.4} />
            </button>
          </div>
        </div>
      </aside>

      {/* Spotlight-style Add URL Modal */}
      {addModalOpen && (
        <div className="pf-modal-backdrop" onClick={() => setAddModalOpen(false)}>
          <div className="pf-modal" onClick={(e) => e.stopPropagation()}>
            <div className="pf-modal-head">
              <h3>手动收录论文或研究博客</h3>
              <button
                type="button"
                className="pf-icon-btn"
                aria-label="关闭弹窗"
                onClick={() => setAddModalOpen(false)}
              >
                <X size={16} />
              </button>
            </div>
            <form onSubmit={handleAddUrl} className="pf-modal-body">
              <input
                autoFocus
                placeholder="粘贴 arXiv 链接（如 https://arxiv.org/abs/2410.24164）或官方博客 URL..."
                value={addUrlInput}
                onChange={(e) => setAddUrlInput(e.target.value)}
              />
              <label className="pf-checkbox">
                <input
                  type="checkbox"
                  checked={addDeepRead}
                  onChange={(e) => setAddDeepRead(e.target.checked)}
                />
                <span>收录后同时触发 {aiDisplayName} 深度精读与方法架构图生成</span>
              </label>
              <div className="pf-modal-foot">
                <button type="button" className="pf-pill-btn" onClick={() => setAddModalOpen(false)}>
                  取消
                </button>
                <button
                  type="submit"
                  className="pf-pill-btn ai"
                  disabled={!addUrlInput.trim() || Boolean(busyMsg)}
                >
                  开始收录
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Self-Evolving Watchlist Manager Sheet */}
      <WatchlistModal
        open={watchlistOpen}
        onClose={() => setWatchlistOpen(false)}
        onNotify={notify}
        onUpdated={() => void loadHealth()}
      />

      {/* Focus Directions & Weekly Frontier Topic Discovery Sheet */}
      <FocusTopicsModal
        open={focusOpen}
        initialTab={focusInitialTab}
        aiName={aiDisplayName}
        onClose={() => setFocusOpen(false)}
        onNotify={notify}
        onUpdated={() => {
          void loadHealth();
          void loadItems();
        }}
        onTriggerSync={() => void handleIngest()}
      />

      {/* First-Run Onboarding Wizard & Settings Studio */}
      <OnboardingModal
        open={onboardingOpen}
        isFirstRun={onboardingFirstRun}
        onClose={handleOnboardingClose}
        onNotify={notify}
        onSettingsChanged={handleOnboardingSettingsChanged}
        onTriggerSync={() => void handleIngest()}
      />

      {/* Subtle Floating Status & Toast Pill */}
      {(busyMsg || toast) && (
        <div className={`pf-toast ${toast?.kind === "err" ? "err" : ""}`}>
          {busyMsg ? (
            <>
              <RefreshCw size={13} className="spin" />
              <span>{busyMsg}</span>
            </>
          ) : (
            <span>{toast?.text}</span>
          )}
        </div>
      )}
    </div>
  );
}
