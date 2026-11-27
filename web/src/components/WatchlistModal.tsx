import React, { useEffect, useState } from "react";
import {
  Activity,
  Pause,
  Pin,
  Play,
  Plus,
  Radar,
  RefreshCw,
  Sparkles,
  X,
} from "lucide-react";
import { api, EvolutionEvent, WatchlistSource } from "../api";

interface WatchlistModalProps {
  open: boolean;
  onClose: () => void;
  onNotify: (text: string, kind?: "ok" | "err") => void;
  onUpdated: () => void;
}

const KIND_FILTERS: ReadonlyArray<{ id: string; label: string }> = [
  { id: "all", label: "全部" },
  { id: "rss", label: "RSS" },
  { id: "web_index", label: "前沿博客" },
  { id: "github_org", label: "GitHub" },
  { id: "x_account", label: "X 账号" },
  { id: "x_topic", label: "X 话题" },
  { id: "newsletter", label: "Newsletter" },
];

const KIND_LABEL_MAP: Record<string, string> = {
  rss: "RSS",
  web_index: "前沿博客",
  github_org: "GitHub",
  x_account: "X 账号",
  x_topic: "X 话题",
  newsletter: "Newsletter",
};

function kindLabel(kind: string): string {
  return KIND_LABEL_MAP[kind] || kind.replace(/_/g, " ");
}

function statusLabel(status: WatchlistSource["status"]): string {
  if (status === "paused") return "已暂停";
  if (status === "pruned") return "已裁剪";
  if (status === "candidate") return "候选";
  return "";
}

function actionLabel(action: string): string {
  const a = action.toLowerCase();
  if (a.includes("promote")) return "晋升";
  if (a.includes("discover") || a.includes("add")) return "发现";
  if (a.includes("pause")) return "暂停";
  if (a.includes("prune")) return "裁剪";
  if (a.includes("upgrade") || a.includes("rss")) return "升级 RSS";
  return action;
}

export const WatchlistModal: React.FC<WatchlistModalProps> = ({
  open,
  onClose,
  onNotify,
  onUpdated,
}) => {
  const [tab, setTab] = useState<"sources" | "log">("sources");
  const [kindFilter, setKindFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("active");
  const [sources, setSources] = useState<WatchlistSource[]>([]);
  const [events, setEvents] = useState<EvolutionEvent[]>([]);
  const [busy, setBusy] = useState(false);
  const [evolveSummary, setEvolveSummary] = useState<string>("");

  const [showAdd, setShowAdd] = useState(false);
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState("rss");
  const [newUrl, setNewUrl] = useState("");
  const [newTopics, setNewTopics] = useState("VLA, Simulation, RL");

  const loadData = async () => {
    try {
      const [srcList, logList] = await Promise.all([
        api.watchlist({ status: statusFilter, kind: kindFilter }),
        api.watchlistLog(40),
      ]);
      setSources(srcList.filter((s) => !s.kind.startsWith("bluesky_")));
      setEvents(logList.filter((ev) => !ev.source_id.startsWith("bsky_")));
    } catch (e) {
      onNotify(`加载关注列表失败: ${(e as Error).message}`, "err");
    }
  };

  useEffect(() => {
    if (open) {
      void loadData();
    }
  }, [open, kindFilter, statusFilter]);

  if (!open) return null;

  const handleTogglePin = async (s: WatchlistSource) => {
    try {
      await api.patchWatchlistSource(s.id, { pinned: !s.pinned });
      await loadData();
    } catch (e) {
      onNotify(`操作失败: ${(e as Error).message}`, "err");
    }
  };

  const handleToggleStatus = async (s: WatchlistSource) => {
    const next = s.status === "active" ? "paused" : "active";
    try {
      await api.patchWatchlistSource(s.id, { status: next });
      await loadData();
      onUpdated();
    } catch (e) {
      onNotify(`切换失败: ${(e as Error).message}`, "err");
    }
  };

  const handleEvolve = async (dryRun: boolean) => {
    setBusy(true);
    setEvolveSummary("");
    try {
      const rep = await api.evolveWatchlist(dryRun);
      const promoted = (rep.promoted as string[]) || [];
      const discovered = (rep.llm_discovered as string[]) || [];
      const paused = (rep.paused as string[]) || [];
      const upgraded = (rep.upgraded_to_rss as string[]) || [];
      setEvolveSummary(
        `${dryRun ? "预览" : "已完成"} · 发现 ${discovered.length} · 晋升 ${promoted.length} · 升级 RSS ${upgraded.length} · 暂停 ${paused.length}`
      );
      await loadData();
      onUpdated();
      onNotify(dryRun ? "已完成自迭代预览" : "关注列表自迭代已完成");
    } catch (e) {
      onNotify(`自迭代失败: ${(e as Error).message}`, "err");
    } finally {
      setBusy(false);
    }
  };

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim() || !newUrl.trim()) return;
    setBusy(true);
    try {
      const rawUrl = newUrl.trim();
      const handle =
        newKind === "x_account"
          ? rawUrl.replace(/^https?:\/\/(?:x|twitter)\.com\//i, "").replace(/^@/, "").split("/")[0]
          : newKind === "x_topic"
            ? rawUrl
            : "";
      const finalUrl =
        newKind === "x_account" && !/^https?:\/\//i.test(rawUrl)
          ? `https://x.com/${handle}`
          : newKind === "x_topic" && !/^https?:\/\//i.test(rawUrl)
            ? `https://x.com/search?q=${encodeURIComponent(rawUrl)}`
            : rawUrl;
      const res = await api.addWatchlistSource({
        name: newName.trim(),
        kind: newKind,
        url: finalUrl,
        handle,
        topics: newTopics
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
        pinned: true,
      });
      setNewName("");
      setNewUrl("");
      setShowAdd(false);
      await loadData();
      onUpdated();
      onNotify(`已添加关注源：${res.source.name}`);
    } catch (err) {
      onNotify(`添加失败: ${(err as Error).message}`, "err");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="pf-modal-backdrop"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="pf-wl-modal-title"
    >
      <div className="pf-modal pf-wl-modal" onClick={(e) => e.stopPropagation()}>
        <div className="pf-modal-head">
          <div className="pf-modal-title-group">
            <span className="pf-focus-head-icon" aria-hidden="true">
              <Radar size={16} strokeWidth={2} />
            </span>
            <h3 id="pf-wl-modal-title">关注列表</h3>
          </div>
          <button type="button" className="pf-icon-btn" onClick={onClose} aria-label="关闭关注列表">
            <X size={16} />
          </button>
        </div>

        <div className="pf-wl-toolbar">
          <div className="pf-segmented" role="tablist" aria-label="关注列表视图">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "sources"}
              className={tab === "sources" ? "active" : ""}
              onClick={() => setTab("sources")}
            >
              关注源 ({sources.length})
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "log"}
              className={tab === "log" ? "active" : ""}
              onClick={() => setTab("log")}
            >
              演进日志 ({events.length})
            </button>
          </div>

          <div className="pf-focus-toolbar-actions">
            <button type="button" className="pf-pill-btn" onClick={() => setShowAdd((v) => !v)}>
              <Plus size={13} />
              <span>新增源</span>
            </button>
            <button
              type="button"
              className="pf-pill-btn"
              onClick={() => void handleEvolve(true)}
              disabled={busy}
            >
              <Activity size={13} />
              <span>预览演进</span>
            </button>
            <button
              type="button"
              className="pf-pill-btn ai"
              onClick={() => void handleEvolve(false)}
              disabled={busy}
            >
              {busy ? <RefreshCw size={13} className="spin" /> : <Sparkles size={13} />}
              <span>自迭代</span>
            </button>
          </div>
        </div>

        {evolveSummary && (
          <div className="pf-wl-banner" role="status">
            {evolveSummary}
          </div>
        )}

        {showAdd && (
          <form onSubmit={handleAdd} className="pf-wl-add-form">
            <input
              placeholder="名称（如 Figure AI / @DrJimFan）"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
            />
            <select
              aria-label="关注源类型"
              value={newKind}
              onChange={(e) => setNewKind(e.target.value)}
            >
              <option value="rss">RSS / Atom</option>
              <option value="web_index">前沿博客</option>
              <option value="github_org">GitHub</option>
              <option value="x_account">X 账号</option>
              <option value="x_topic">X 话题</option>
              <option value="newsletter">Newsletter</option>
            </select>
            <input
              placeholder="URL 或 X Handle"
              value={newUrl}
              onChange={(e) => setNewUrl(e.target.value)}
            />
            <input
              placeholder="标签（逗号分隔）"
              value={newTopics}
              onChange={(e) => setNewTopics(e.target.value)}
            />
            <button type="submit" className="pf-pill-btn ai" disabled={busy}>
              保存
            </button>
          </form>
        )}

        {tab === "sources" ? (
          <>
            <div className="pf-wl-filters">
              <div className="pf-wl-chips">
                {KIND_FILTERS.map((k) => (
                  <button
                    key={k.id}
                    type="button"
                    className={`pf-chip-btn ${kindFilter === k.id ? "active" : ""}`}
                    onClick={() => setKindFilter(k.id)}
                  >
                    {k.label}
                  </button>
                ))}
              </div>
              <select
                aria-label="状态筛选"
                className="pf-wl-select"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">全部状态</option>
                <option value="active">启用中</option>
                <option value="candidate">候选</option>
                <option value="paused">已暂停</option>
                <option value="pruned">已裁剪</option>
              </select>
            </div>

            <div className="pf-wl-list">
              {sources.map((s) => {
                const inactive = s.status !== "active";
                const abnormalLabel = statusLabel(s.status);
                return (
                  <div key={s.id} className={`pf-wl-row ${inactive ? "is-muted" : ""}`}>
                    <div className="pf-wl-info">
                      <div className="pf-wl-name-line">
                        <strong className="pf-wl-title">{s.name}</strong>
                        {abnormalLabel && (
                          <span className="pf-wl-quiet-note">{abnormalLabel}</span>
                        )}
                        {s.consecutive_failures > 0 && (
                          <span className="pf-wl-fail-note">
                            <span className="pf-wl-fail-dot" aria-hidden="true" />
                            失败 {s.consecutive_failures}
                          </span>
                        )}
                      </div>

                      <div className="pf-wl-url">
                        <span className="pf-wl-kind-inline">{kindLabel(s.kind)}</span>
                        <span className="pf-wl-sep" aria-hidden="true">
                          ·
                        </span>
                        <span className="pf-wl-url-text">
                          {s.handle ? `@${s.handle} · ${s.url}` : s.url}
                        </span>
                      </div>

                      <div className="pf-wl-meta-row">
                        <span className="pf-wl-metrics">
                          信任 {(s.trust_score * 100).toFixed(0)}% · 命中 {s.high_signal_items}/
                          {s.items_fetched}
                        </span>
                        {s.topics.length > 0 && (
                          <div className="pf-wl-tags">
                            {s.topics.slice(0, 4).map((t) => (
                              <span key={t} className="pf-tag">
                                {t}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>

                    <div className="pf-wl-actions">
                      <button
                        type="button"
                        className={`pf-icon-btn ${s.pinned ? "starred" : ""}`}
                        onClick={() => void handleTogglePin(s)}
                        aria-label={s.pinned ? `取消固定 ${s.name}` : `固定保护 ${s.name}`}
                        title={s.pinned ? "已固定（免自动裁剪）" : "固定保护"}
                      >
                        <Pin size={14} />
                      </button>
                      <button
                        type="button"
                        className="pf-icon-btn"
                        onClick={() => void handleToggleStatus(s)}
                        aria-label={s.status === "active" ? `暂停 ${s.name}` : `恢复 ${s.name}`}
                        title={s.status === "active" ? "暂停抓取" : "恢复抓取"}
                      >
                        {s.status === "active" ? <Pause size={14} /> : <Play size={14} />}
                      </button>
                    </div>
                  </div>
                );
              })}

              {sources.length === 0 && (
                <div className="pf-focus-empty compact">
                  <h4>当前筛选下暂无关注源</h4>
                  <button
                    type="button"
                    className="pf-pill-btn"
                    onClick={() => {
                      if (kindFilter !== "all" || statusFilter !== "all") {
                        setKindFilter("all");
                        setStatusFilter("all");
                      } else {
                        setShowAdd(true);
                      }
                    }}
                  >
                    {kindFilter !== "all" || statusFilter !== "all" ? "显示全部源" : "新增关注源"}
                  </button>
                </div>
              )}
            </div>
          </>
        ) : (
          <div className="pf-wl-list">
            {events.map((ev, idx) => (
              <div key={`${ev.run_id}_${idx}`} className="pf-wl-row">
                <div className="pf-wl-info">
                  <div className="pf-wl-log-head">
                    <strong className="pf-wl-title">{ev.source_name || ev.source_id}</strong>
                    <span className="pf-wl-log-time">
                      {ev.timestamp.slice(0, 16).replace("T", " ")}
                    </span>
                  </div>
                  <div className="pf-wl-log-detail">
                    <span className="pf-wl-action-tag">{actionLabel(ev.action)}</span>
                    <span className="pf-wl-log-diff">
                      {ev.previous_status ? `${ev.previous_status} → ${ev.new_status}` : ev.new_status}
                      {ev.reason ? ` · ${ev.reason}` : ""}
                    </span>
                  </div>
                </div>
              </div>
            ))}
            {events.length === 0 && (
              <div className="pf-focus-empty compact">
                <h4>暂无演进记录</h4>
                <button
                  type="button"
                  className="pf-pill-btn"
                  onClick={() => void handleEvolve(true)}
                  disabled={busy}
                >
                  预览一次演进
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};

export default WatchlistModal;
