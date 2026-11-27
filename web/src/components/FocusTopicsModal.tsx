import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Compass,
  ExternalLink,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldBan,
  Sparkles,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import {
  AntiInterestRule,
  api,
  FocusProfileResponse,
  FocusTopic,
  ScopeSyncResult,
  ScreenedRejection,
  TopicOptimizationReport,
  TopicProposal,
} from "../api";

export type FocusModalTab = "proposals" | "profile" | "rejections";

interface FocusTopicsModalProps {
  open: boolean;
  initialTab?: FocusModalTab;
  aiName?: string;
  onClose: () => void;
  onNotify: (text: string, kind?: "ok" | "err") => void;
  onUpdated: () => void;
  onTriggerSync?: () => void;
}

const PROPOSAL_FILTERS: ReadonlyArray<{
  id: "pending" | "accepted" | "dismissed";
  label: string;
}> = [
  { id: "pending", label: "待审阅" },
  { id: "accepted", label: "已采纳" },
  { id: "dismissed", label: "已忽略" },
];

const REJECTION_SOURCE_FILTERS: ReadonlyArray<{
  id: "all" | "social" | "blog" | "paper";
  label: string;
}> = [
  { id: "all", label: "全部" },
  { id: "social", label: "X (Social)" },
  { id: "blog", label: "Blog" },
  { id: "paper", label: "论文" },
];

function parseListInput(raw: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of raw.split(/[,，;；\n]+/)) {
    const cleaned = part.trim();
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
  }
  return out;
}

function formatDateTime(iso?: string | null): string {
  if (!iso) return "";
  const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  if (m) {
    const curYear = String(new Date().getFullYear());
    return m[1] === curYear ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
  }
  const d = iso.match(/^(\d{4}-\d{2}-\d{2})/);
  return d ? d[1] : iso.slice(0, 16);
}

function formatNoveltyPercent(score: number): number {
  if (!Number.isFinite(score) || score <= 0) return 0;
  if (score <= 1) return Math.round(score * 100);
  if (score <= 10) return Math.round(score * 10);
  return Math.min(100, Math.round(score));
}

function proposalTypeLabel(t: TopicProposal["proposal_type"]): string {
  if (t === "expand_aliases") return "扩展词库";
  if (t === "new_anti_rule") return "屏蔽规则";
  return "新方向";
}

function categoryLabel(c: FocusTopic["category"]): string {
  if (c === "core") return "核心";
  if (c === "adjacent") return "扩展";
  return "前沿";
}

function sourceOriginLabel(src?: string): string {
  const s = (src || "").toLowerCase();
  if (!s || s === "default" || s === "seed" || s === "builtin" || s === "config") return "默认";
  if (s.includes("weekly") || s.includes("discover") || s.includes("radar") || s.includes("proposal")) {
    return "每周发现";
  }
  if (s.includes("user") || s.includes("custom") || s.includes("manual")) return "自定义";
  return src || "默认";
}

function rejectionSourceBadge(item: ScreenedRejection): { label: string; color: string } {
  const name = item.source_name || "";
  if (item.source_type === "social" || name.startsWith("x_")) {
    return { label: name.startsWith("x_") ? `X · ${name.slice(2)}` : "X (Social)", color: "#0ea5e9" };
  }
  if (item.source_type === "paper" || name === "arxiv" || name === "huggingface") {
    return { label: name === "huggingface" ? "Hugging Face" : "arXiv / 论文", color: "#ef4444" };
  }
  return { label: name ? name.replace(/_/g, " ") : "Blog", color: "#10b981" };
}

function buildScopeSyncSummary(prefix: string, sync?: ScopeSyncResult): string {
  if (!sync) return `${prefix}，已同步 arXiv 检索词、Blog/X 语义审核规则与 X 话题源`;
  const parts: string[] = [];
  if (typeof sync.arxiv_query_count === "number" && sync.arxiv_query_count > 0) {
    parts.push(`arXiv 检索词（${sync.arxiv_query_count} 组）`);
  } else {
    parts.push("arXiv 检索词");
  }
  parts.push("Blog/X 语义审核规则");
  const xCreated = sync.x_topics_created?.length || 0;
  const xUpdated = sync.x_topics_updated?.length || 0;
  const xPaused = sync.x_topics_paused?.length || 0;
  if (xCreated + xUpdated + xPaused > 0) {
    const xDetail: string[] = [];
    if (xCreated > 0) xDetail.push(`新增 ${xCreated}`);
    if (xUpdated > 0) xDetail.push(`更新 ${xUpdated}`);
    if (xPaused > 0) xDetail.push(`暂停 ${xPaused}`);
    parts.push(`X 话题源（${xDetail.join(" / ")}）`);
  } else {
    parts.push("X 话题源");
  }
  return `${prefix}，已同步 ${parts.join("、")}`;
}

export const FocusTopicsModal: React.FC<FocusTopicsModalProps> = ({
  open,
  initialTab = "proposals",
  aiName = "AI",
  onClose,
  onNotify,
  onUpdated,
  onTriggerSync,
}) => {
  const [tab, setTab] = useState<FocusModalTab>(initialTab);
  const [profile, setProfile] = useState<FocusProfileResponse | null>(null);
  const [proposals, setProposals] = useState<TopicProposal[]>([]);
  const [proposalFilter, setProposalFilter] = useState<"pending" | "accepted" | "dismissed">("pending");
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  const [rejections, setRejections] = useState<ScreenedRejection[]>([]);
  const [rejectionFilter, setRejectionFilter] = useState<"all" | "social" | "blog" | "paper">("all");
  const [totalRejectionsCount, setTotalRejectionsCount] = useState<number>(0);

  const [loading, setLoading] = useState(false);
  const [discoverBusy, setDiscoverBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [inlineBanner, setInlineBanner] = useState<string | null>(null);

  // Add Focus Topic state
  const [showAddTopic, setShowAddTopic] = useState(false);
  const [newTopicName, setNewTopicName] = useState("");
  const [newTopicDesc, setNewTopicDesc] = useState("");
  const [newTopicAliases, setNewTopicAliases] = useState("");
  const [newTopicCategory, setNewTopicCategory] = useState<FocusTopic["category"]>("emerging");
  const [newTopicArxiv, setNewTopicArxiv] = useState("");
  const [newTopicX, setNewTopicX] = useState("");
  const [autoOptimizeOnCreate, setAutoOptimizeOnCreate] = useState(true);
  const [draftPreviewOpt, setDraftPreviewOpt] = useState<TopicOptimizationReport | null>(null);

  // Last optimization result banner (after creating or optimizing a topic)
  const [lastOptResult, setLastOptResult] = useState<{
    topic: FocusTopic;
    optimization: TopicOptimizationReport;
    scopeSync?: ScopeSyncResult;
  } | null>(null);

  // Inline Edit Focus Topic state
  const [editingTopicId, setEditingTopicId] = useState<string | null>(null);
  const [editTopicName, setEditTopicName] = useState("");
  const [editTopicDesc, setEditTopicDesc] = useState("");
  const [editTopicAliases, setEditTopicAliases] = useState("");
  const [editTopicCategory, setEditTopicCategory] = useState<FocusTopic["category"]>("core");
  const [editTopicArxiv, setEditTopicArxiv] = useState("");
  const [editTopicX, setEditTopicX] = useState("");
  const [editPreviewOpt, setEditPreviewOpt] = useState<TopicOptimizationReport | null>(null);

  // Confirm delete inline guards
  const [confirmDeleteTopicId, setConfirmDeleteTopicId] = useState<string | null>(null);
  const [confirmDeleteAntiId, setConfirmDeleteAntiId] = useState<string | null>(null);

  // Add Anti-Rule state
  const [showAddAnti, setShowAddAnti] = useState(false);
  const [newAntiLabel, setNewAntiLabel] = useState("");
  const [newAntiDesc, setNewAntiDesc] = useState("");

  const loadProfile = useCallback(async () => {
    const prof = await api.focusProfile();
    setProfile(prof);
    return prof;
  }, []);

  const loadProposals = useCallback(async (status: "pending" | "accepted" | "dismissed") => {
    const list = await api.topicProposals(status, 50);
    setProposals(list);
    setSelectedIds(new Set());
    return list;
  }, []);

  const loadRejections = useCallback(async (sourceType: "all" | "social" | "blog" | "paper") => {
    const list = await api.screenedRejections({ limit: 80, source_type: sourceType });
    setRejections(list);
    if (sourceType === "all") {
      setTotalRejectionsCount(list.length);
    }
    return list;
  }, []);

  useEffect(() => {
    if (!open) return;
    const nextPropFilter = initialTab === "proposals" ? "pending" : proposalFilter;
    setTab(initialTab);
    if (initialTab === "proposals") {
      setProposalFilter("pending");
    }
    setInlineBanner(null);
    setLastOptResult(null);
    setDraftPreviewOpt(null);
    setEditPreviewOpt(null);
    setConfirmDeleteTopicId(null);
    setConfirmDeleteAntiId(null);
    setEditingTopicId(null);
    setLoading(true);
    Promise.all([
      loadProfile(),
      loadProposals(nextPropFilter),
      loadRejections(rejectionFilter),
    ])
      .catch((e) => {
        onNotify(`加载关注方向数据失败: ${(e as Error).message}`, "err");
      })
      .finally(() => setLoading(false));
  }, [open, initialTab]);

  useEffect(() => {
    if (!open) return;
    void loadProposals(proposalFilter).catch((e) => {
      onNotify(`加载提案失败: ${(e as Error).message}`, "err");
    });
  }, [proposalFilter]);

  useEffect(() => {
    if (!open) return;
    void loadRejections(rejectionFilter).catch((e) => {
      onNotify(`加载拦截记录失败: ${(e as Error).message}`, "err");
    });
  }, [rejectionFilter]);

  const activeTopicsCount = useMemo(
    () => (profile?.topics || []).filter((t) => t.active).length,
    [profile?.topics]
  );

  const pendingCount = profile?.pending_proposals_count ?? 0;

  if (!open) return null;

  const toggleSelectProposal = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const allPendingSelected =
    proposalFilter === "pending" && proposals.length > 0 && selectedIds.size === proposals.length;

  const handleToggleSelectAll = () => {
    if (allPendingSelected) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(proposals.map((p) => p.id)));
    }
  };

  const handleDiscoverNow = async () => {
    if (discoverBusy) return;
    setDiscoverBusy(true);
    setInlineBanner(null);
    try {
      const res = await api.discoverTopics({ force: true });
      setProposalFilter("pending");
      await Promise.all([loadProfile(), loadProposals("pending")]);
      onUpdated();
      const created = res.proposals?.length ?? res.run?.proposals_created ?? 0;
      onNotify(
        created > 0
          ? `雷达探索完成：发现 ${created} 个前沿新方向待审阅`
          : "雷达探索完成，当前关注方向已充分覆盖近期前沿"
      );
    } catch (e) {
      onNotify(`探索新方向失败: ${(e as Error).message}`, "err");
    } finally {
      setDiscoverBusy(false);
    }
  };

  const handleReviewBatch = async (acceptIds: string[], dismissIds: string[]) => {
    if (acceptIds.length === 0 && dismissIds.length === 0) return;
    setReviewBusy(true);
    try {
      const res = await api.reviewProposals({
        accept_ids: acceptIds,
        dismiss_ids: dismissIds,
      });
      await Promise.all([loadProfile(), loadProposals(proposalFilter)]);
      onUpdated();
      if (res.accepted.length > 0) {
        const msg = buildScopeSyncSummary(`已采纳 ${res.accepted.length} 项方向更新`, res.scope_sync);
        setInlineBanner(msg);
        onNotify(`已采纳 ${res.accepted.length} 项并更新抓取范围`);
      } else if (res.dismissed.length > 0) {
        onNotify(`已忽略 ${res.dismissed.length} 项提案`);
      }
    } catch (e) {
      onNotify(`审阅操作失败: ${(e as Error).message}`, "err");
    } finally {
      setReviewBusy(false);
    }
  };

  const handleSingleProposal = async (id: string, action: "accept" | "dismiss") => {
    setBusyKey(`prop:${id}`);
    try {
      const res = await api.reviewProposals({
        accept_ids: action === "accept" ? [id] : [],
        dismiss_ids: action === "dismiss" ? [id] : [],
      });
      await Promise.all([loadProfile(), loadProposals(proposalFilter)]);
      onUpdated();
      if (action === "accept") {
        setInlineBanner(buildScopeSyncSummary("已更新关注方向", res.scope_sync));
        onNotify("已采纳该方向并同步检索范围");
      } else {
        onNotify("已忽略该提案");
      }
    } catch (e) {
      onNotify(`操作失败: ${(e as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handlePreviewOptimizeNewTopic = async () => {
    if (!newTopicName.trim() || busyKey) return;
    setBusyKey("preview-opt-new");
    try {
      const res = await api.optimizeFocusTopicDraft({
        name: newTopicName.trim(),
        description: newTopicDesc.trim(),
        aliases: parseListInput(newTopicAliases),
        arxiv_terms: parseListInput(newTopicArxiv),
        x_query_terms: parseListInput(newTopicX),
        category: newTopicCategory,
      });
      setNewTopicName(res.topic.name);
      setNewTopicDesc(res.topic.description);
      setNewTopicAliases(res.topic.aliases.join(", "));
      setNewTopicArxiv(res.topic.arxiv_terms.join(", "));
      setNewTopicX(res.topic.x_query_terms.join(", "));
      setDraftPreviewOpt(res.optimization);
      // Already optimized in preview so saving won't overwrite manual adjustments or double-run LLM
      setAutoOptimizeOnCreate(false);
      onNotify(
        res.optimization.mode === "llm"
          ? `${aiName} 语义与检索词预优化完成，可微调后保存`
          : "已完成本地规则语义补全，可微调后保存"
      );
    } catch (err) {
      onNotify(`预优化失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleCreateTopic = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTopicName.trim()) return;
    setBusyKey("create-topic");
    try {
      const res = await api.createFocusTopic({
        name: newTopicName.trim(),
        description: newTopicDesc.trim(),
        aliases: parseListInput(newTopicAliases),
        arxiv_terms: parseListInput(newTopicArxiv),
        x_query_terms: parseListInput(newTopicX),
        category: newTopicCategory,
        auto_optimize: autoOptimizeOnCreate,
      });
      setNewTopicName("");
      setNewTopicDesc("");
      setNewTopicAliases("");
      setNewTopicArxiv("");
      setNewTopicX("");
      setNewTopicCategory("emerging");
      setAutoOptimizeOnCreate(true);
      setDraftPreviewOpt(null);
      setShowAddTopic(false);
      await loadProfile();
      onUpdated();
      if (res.optimization?.optimized) {
        setInlineBanner(null);
        setLastOptResult({
          topic: res.topic,
          optimization: res.optimization,
          scopeSync: res.scope_sync,
        });
        onNotify(
          res.optimization.mode === "llm"
            ? `已新增并完成 ${aiName} 语义与检索词优化：${res.topic.name}`
            : `已新增并自动补全检索词：${res.topic.name}`
        );
      } else {
        setLastOptResult(null);
        setInlineBanner(buildScopeSyncSummary(`已新增方向「${res.topic.name}」`, res.scope_sync));
        onNotify(`已新增关注方向：${res.topic.name}`);
      }
    } catch (err) {
      onNotify(`新增方向失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleOptimizeExistingTopic = async (t: FocusTopic) => {
    if (busyKey) return;
    setBusyKey(`opt-topic:${t.id}`);
    try {
      const res = await api.optimizeFocusTopic(t.id);
      await loadProfile();
      onUpdated();
      setInlineBanner(null);
      setLastOptResult({
        topic: res.topic,
        optimization: res.optimization,
        scopeSync: res.scope_sync,
      });
      if (editingTopicId === t.id) {
        setEditTopicName(res.topic.name);
        setEditTopicDesc(res.topic.description);
        setEditTopicAliases(res.topic.aliases.join(", "));
        setEditTopicArxiv(res.topic.arxiv_terms.join(", "));
        setEditTopicX(res.topic.x_query_terms.join(", "));
      }
      onNotify(
        res.optimization.mode === "llm"
          ? `已完成 ${aiName} 语义与 arXiv/X 检索词优化：${res.topic.name}`
          : `已完成本地规则检索词补全：${res.topic.name}`
      );
    } catch (err) {
      onNotify(`优化方向失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handlePreviewOptimizeEditTopic = async (id: string) => {
    if (!editTopicName.trim() || busyKey) return;
    setBusyKey(`preview-opt-edit:${id}`);
    try {
      const res = await api.optimizeFocusTopicDraft({
        id,
        name: editTopicName.trim(),
        description: editTopicDesc.trim(),
        aliases: parseListInput(editTopicAliases),
        arxiv_terms: parseListInput(editTopicArxiv),
        x_query_terms: parseListInput(editTopicX),
        category: editTopicCategory,
      });
      setEditTopicName(res.topic.name);
      setEditTopicDesc(res.topic.description);
      setEditTopicAliases(res.topic.aliases.join(", "));
      setEditTopicArxiv(res.topic.arxiv_terms.join(", "));
      setEditTopicX(res.topic.x_query_terms.join(", "));
      setEditPreviewOpt(res.optimization);
      onNotify(`已生成 ${aiName} 优化建议，确认后点击「保存并同步」生效`);
    } catch (err) {
      onNotify(`优化建议生成失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const startEditTopic = (t: FocusTopic) => {
    setEditingTopicId(t.id);
    setEditTopicName(t.name);
    setEditTopicDesc(t.description);
    setEditTopicAliases(t.aliases.join(", "));
    setEditTopicCategory(t.category);
    setEditTopicArxiv(t.arxiv_terms.join(", "));
    setEditTopicX(t.x_query_terms.join(", "));
    setEditPreviewOpt(null);
    setConfirmDeleteTopicId(null);
  };

  const handleSaveTopicEdit = async (e: React.FormEvent, id: string) => {
    e.preventDefault();
    if (!editTopicName.trim()) return;
    setBusyKey(`edit-topic:${id}`);
    try {
      const res = await api.patchFocusTopic(id, {
        name: editTopicName.trim(),
        description: editTopicDesc.trim(),
        aliases: parseListInput(editTopicAliases),
        arxiv_terms: parseListInput(editTopicArxiv),
        x_query_terms: parseListInput(editTopicX),
        category: editTopicCategory,
      });
      setEditingTopicId(null);
      setEditPreviewOpt(null);
      await loadProfile();
      onUpdated();
      setLastOptResult(null);
      setInlineBanner(buildScopeSyncSummary(`已更新方向「${res.topic.name}」`, res.scope_sync));
      onNotify(`已保存方向修改：${res.topic.name}`);
    } catch (err) {
      onNotify(`更新失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleTopicActive = async (t: FocusTopic) => {
    setBusyKey(`toggle-topic:${t.id}`);
    try {
      const res = await api.patchFocusTopic(t.id, { active: !t.active });
      await loadProfile();
      onUpdated();
      onNotify(res.topic.active ? `已启用方向：${res.topic.name}` : `已暂停方向：${res.topic.name}`);
    } catch (err) {
      onNotify(`切换状态失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeleteTopic = async (t: FocusTopic) => {
    setBusyKey(`del-topic:${t.id}`);
    try {
      await api.deleteFocusTopic(t.id);
      setConfirmDeleteTopicId(null);
      if (editingTopicId === t.id) setEditingTopicId(null);
      await loadProfile();
      onUpdated();
      onNotify(`已删除方向：${t.name}`);
    } catch (err) {
      onNotify(`删除失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleCreateAntiRule = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newAntiLabel.trim() || !newAntiDesc.trim()) return;
    setBusyKey("create-anti");
    try {
      const res = await api.createAntiRule({
        label: newAntiLabel.trim(),
        description: newAntiDesc.trim(),
      });
      setNewAntiLabel("");
      setNewAntiDesc("");
      setShowAddAnti(false);
      await loadProfile();
      onUpdated();
      onNotify(`已添加语义屏蔽规则：${res.rule.label}`);
    } catch (err) {
      onNotify(`添加规则失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleToggleAntiRule = async (rule: AntiInterestRule) => {
    setBusyKey(`toggle-anti:${rule.id}`);
    try {
      await api.patchAntiRule(rule.id, { active: !rule.active });
      await loadProfile();
      onUpdated();
    } catch (err) {
      onNotify(`切换屏蔽规则失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleDeleteAntiRule = async (rule: AntiInterestRule) => {
    setBusyKey(`del-anti:${rule.id}`);
    try {
      await api.deleteAntiRule(rule.id);
      setConfirmDeleteAntiId(null);
      await loadProfile();
      onUpdated();
      onNotify(`已删除屏蔽规则：${rule.label}`);
    } catch (err) {
      onNotify(`删除规则失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const handleRescueRejection = async (item: ScreenedRejection) => {
    setBusyKey(`rescue:${item.item_id}`);
    try {
      await api.rescueRejection(item.item_id, true);
      setRejections((prev) => prev.filter((r) => r.item_id !== item.item_id));
      setTotalRejectionsCount((c) => Math.max(0, c - 1));
      onUpdated();
      onNotify(`已放行并收录：${item.title.slice(0, 36)}`);
    } catch (err) {
      onNotify(`放行失败: ${(err as Error).message}`, "err");
    } finally {
      setBusyKey(null);
    }
  };

  const lastRun = profile?.schedule?.last_run || null;
  const nextRunAt = profile?.schedule?.next_run_at || "";

  return (
    <div
      className="pf-modal-backdrop"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="pf-focus-modal-title"
    >
      <div className="pf-modal pf-wl-modal pf-focus-modal" onClick={(e) => e.stopPropagation()}>
        {/* Header */}
        <div className="pf-modal-head">
          <div className="pf-modal-title-group">
            <span className="pf-focus-head-icon" aria-hidden="true">
              <Compass size={16} strokeWidth={2} />
            </span>
            <h3 id="pf-focus-modal-title">关注方向</h3>
          </div>
          <button
            type="button"
            className="pf-icon-btn"
            onClick={onClose}
            aria-label="关闭关注方向"
          >
            <X size={16} />
          </button>
        </div>

        {/* Toolbar */}
        <div className="pf-wl-toolbar">
          <div className="pf-segmented" role="tablist" aria-label="关注方向视图切换">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "proposals"}
              className={tab === "proposals" ? "active" : ""}
              onClick={() => setTab("proposals")}
            >
              <span>本周推送</span>
              {pendingCount > 0 && <span className="pf-focus-seg-badge">{pendingCount}</span>}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "profile"}
              className={tab === "profile" ? "active" : ""}
              onClick={() => setTab("profile")}
            >
              <span>关注方向 ({activeTopicsCount})</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "rejections"}
              className={tab === "rejections" ? "active" : ""}
              onClick={() => setTab("rejections")}
            >
              <span>语义拦截记录 ({totalRejectionsCount})</span>
            </button>
          </div>

          <div className="pf-focus-toolbar-actions">
            {tab === "proposals" && (
              <button
                type="button"
                className="pf-pill-btn ai"
                onClick={() => void handleDiscoverNow()}
                disabled={discoverBusy}
              >
                {discoverBusy ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
                <span>{discoverBusy ? "雷达探索中..." : "立即探索新方向"}</span>
              </button>
            )}
            {tab === "profile" && (
              <button
                type="button"
                className="pf-pill-btn ai"
                onClick={() => setShowAddTopic((v) => !v)}
              >
                <Plus size={13} />
                <span>{showAddTopic ? "收起表单" : "新增方向"}</span>
              </button>
            )}
            {tab === "rejections" && (
              <button
                type="button"
                className="pf-pill-btn"
                onClick={() => void loadRejections(rejectionFilter)}
                disabled={loading}
              >
                <RefreshCw size={13} className={loading ? "spin" : ""} />
                <span>刷新</span>
              </button>
            )}
          </div>
        </div>

        {/* Rich AI Optimization Summary Card after creating or optimizing a topic */}
        {lastOptResult && (
          <div className="pf-focus-opt-card" role="status">
            <div className="pf-focus-opt-head">
              <div className="pf-focus-opt-title-wrap">
                <Sparkles size={14} />
                <strong>已优化「{lastOptResult.topic.name}」</strong>
                <span className="pf-focus-scope-pill">
                  {lastOptResult.optimization.mode === "llm"
                    ? `${aiName} 语义与检索词优化`
                    : "本地规则补全"}
                </span>
              </div>
              <div className="pf-focus-confirm-actions">
                <button
                  type="button"
                  className="pf-pill-btn pf-focus-compact-btn"
                  onClick={() => {
                    setTab("profile");
                    startEditTopic(lastOptResult.topic);
                  }}
                >
                  <Pencil size={11} />
                  <span>微调编辑</span>
                </button>
                {onTriggerSync && (
                  <button
                    type="button"
                    className="pf-pill-btn ai pf-focus-compact-btn"
                    onClick={() => {
                      onTriggerSync();
                      onClose();
                    }}
                  >
                    <RefreshCw size={12} />
                    <span>立即同步新范围</span>
                  </button>
                )}
                <button
                  type="button"
                  className="pf-icon-btn pf-focus-mini-close"
                  aria-label="关闭优化摘要"
                  onClick={() => setLastOptResult(null)}
                >
                  <X size={13} />
                </button>
              </div>
            </div>

            {lastOptResult.optimization.summary_zh && (
              <p className="pf-focus-opt-summary">{lastOptResult.optimization.summary_zh}</p>
            )}

            {lastOptResult.optimization.changes_zh.length > 0 && (
              <div className="pf-focus-opt-changes">
                {lastOptResult.optimization.changes_zh.map((chg, idx) => (
                  <span key={`${chg}-${idx}`} className="pf-focus-opt-change-pill">
                    <Check size={10} />
                    <span>{chg}</span>
                  </span>
                ))}
              </div>
            )}

            {(lastOptResult.optimization.overlap_warnings_zh.length > 0 ||
              lastOptResult.optimization.warning) && (
              <div className="pf-focus-opt-warn">
                <AlertTriangle size={12} />
                <span>
                  {[
                    lastOptResult.optimization.warning,
                    ...lastOptResult.optimization.overlap_warnings_zh,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </div>
            )}

            <div className="pf-focus-opt-terms">
              {lastOptResult.topic.arxiv_terms.length > 0 && (
                <div className="pf-focus-opt-term-row">
                  <span className="pf-focus-scope-label">arXiv</span>
                  <div className="pf-wl-tags">
                    {lastOptResult.topic.arxiv_terms.map((term) => (
                      <span key={term} className="pf-focus-query-pill">
                        {term}
                      </span>
                    ))}
                  </div>
                </div>
              )}
              {lastOptResult.topic.x_query_terms.length > 0 && (
                <div className="pf-focus-opt-term-row">
                  <span className="pf-focus-scope-label">X 话题</span>
                  <div className="pf-wl-tags">
                    {lastOptResult.topic.x_query_terms.map((term) => (
                      <span key={term} className="pf-focus-query-pill x">
                        {term}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {(lastOptResult.optimization.arxiv_query_preview ||
              lastOptResult.optimization.x_query_preview) && (
              <details className="pf-focus-opt-details">
                <summary>查看生成的 arXiv / X 检索式与同步状态</summary>
                <div className="pf-focus-opt-query-box">
                  {lastOptResult.optimization.arxiv_query_preview && (
                    <div className="pf-focus-opt-query-line">
                      <span>arXiv Query</span>
                      <code>{lastOptResult.optimization.arxiv_query_preview}</code>
                    </div>
                  )}
                  {lastOptResult.optimization.x_query_preview && (
                    <div className="pf-focus-opt-query-line">
                      <span>X Query</span>
                      <code>{lastOptResult.optimization.x_query_preview}</code>
                    </div>
                  )}
                  {lastOptResult.scopeSync && (
                    <div className="pf-focus-opt-sync-note">
                      {buildScopeSyncSummary("范围同步", lastOptResult.scopeSync)}
                    </div>
                  )}
                </div>
              </details>
            )}
          </div>
        )}

        {/* Inline Confirmation Banner after scope updates */}
        {inlineBanner && !lastOptResult && (
          <div className="pf-focus-confirm-banner" role="status">
            <div className="pf-focus-confirm-text">
              <CheckCircle2 size={15} />
              <span>{inlineBanner}</span>
            </div>
            <div className="pf-focus-confirm-actions">
              {onTriggerSync && (
                <button
                  type="button"
                  className="pf-pill-btn ai pf-focus-compact-btn"
                  onClick={() => {
                    onTriggerSync();
                    onClose();
                  }}
                >
                  <RefreshCw size={12} />
                  <span>立即同步新范围</span>
                </button>
              )}
              <button
                type="button"
                className="pf-icon-btn pf-focus-mini-close"
                aria-label="关闭提示"
                onClick={() => setInlineBanner(null)}
              >
                <X size={13} />
              </button>
            </div>
          </div>
        )}

        {/* TAB 1: Weekly Proposals */}
        {tab === "proposals" && (
          <>
            <div className="pf-focus-meta-strip">
              <div className="pf-focus-meta-info">
                <div className="pf-focus-meta-line">
                  <Clock size={12} />
                  {lastRun ? (
                    <span>
                      上次运行 {formatDateTime(lastRun.finished_at || lastRun.started_at)} · 扫描{" "}
                      {lastRun.sources_scanned} 个信号源
                      {nextRunAt ? ` · 下次自动探索 ${formatDateTime(nextRunAt)}` : ""}
                    </span>
                  ) : (
                    <span>
                      每周一 09:30 自动探索具身智能与机器人前沿新术语与方向
                      {nextRunAt ? ` · 下次 ${formatDateTime(nextRunAt)}` : ""}
                    </span>
                  )}
                </div>
                {lastRun?.summary_zh && (
                  <p className="pf-focus-meta-summary">{lastRun.summary_zh}</p>
                )}
              </div>

              <div className="pf-wl-chips">
                {PROPOSAL_FILTERS.map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    className={`pf-chip-btn ${proposalFilter === f.id ? "active" : ""}`}
                    onClick={() => setProposalFilter(f.id)}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="pf-focus-scroll">
              {loading && proposals.length === 0 ? (
                <div className="pf-focus-skeleton-list" aria-busy="true">
                  <div className="pf-focus-skeleton" />
                  <div className="pf-focus-skeleton" />
                </div>
              ) : proposals.length === 0 ? (
                <div className="pf-focus-empty">
                  <Compass size={26} strokeWidth={1.5} />
                  <h4>
                    {proposalFilter === "pending"
                      ? "本周暂无待审阅的新方向提案"
                      : proposalFilter === "accepted"
                        ? "暂无已采纳的历史提案"
                        : "暂无已忽略的历史提案"}
                  </h4>
                  <p>
                    {proposalFilter === "pending"
                      ? "前沿雷达会每周自动从 arXiv、研究博客与 X 社区提炼新兴研究术语，你也可以立即手动探索。"
                      : "采纳或忽略后的方向提案会留档在这里，便于回顾研究脉络。"}
                  </p>
                  {proposalFilter === "pending" && (
                    <button
                      type="button"
                      className="pf-pill-btn ai"
                      onClick={() => void handleDiscoverNow()}
                      disabled={discoverBusy}
                    >
                      {discoverBusy ? <Loader2 size={13} className="spin" /> : <Sparkles size={13} />}
                      <span>立即探索新方向</span>
                    </button>
                  )}
                </div>
              ) : (
                proposals.map((p) => {
                  const isPending = p.status === "pending";
                  const checked = selectedIds.has(p.id);
                  const isBusy = busyKey === `prop:${p.id}`;
                  const noveltyPct = formatNoveltyPercent(p.novelty_score);
                  return (
                    <article
                      key={p.id}
                      className={`pf-focus-prop-card ${checked ? "is-selected" : ""}`}
                    >
                      {isPending && (
                        <button
                          type="button"
                          role="checkbox"
                          aria-checked={checked}
                          aria-label={`选择提案：${p.name}`}
                          className={`pf-focus-checkbox ${checked ? "checked" : ""}`}
                          onClick={() => toggleSelectProposal(p.id)}
                        >
                          {checked && <Check size={12} strokeWidth={2.8} />}
                        </button>
                      )}

                      <div className="pf-focus-prop-main">
                        <div className="pf-focus-prop-head">
                          <div className="pf-focus-prop-title-wrap">
                            <strong className="pf-focus-prop-title">{p.name}</strong>
                            <span className={`pf-focus-type-pill t-${p.proposal_type}`}>
                              {proposalTypeLabel(p.proposal_type)}
                            </span>
                          </div>

                          {isPending && (
                            <div className="pf-focus-prop-quick">
                              <button
                                type="button"
                                className="pf-focus-inline-btn accept"
                                disabled={isBusy || reviewBusy}
                                onClick={() => void handleSingleProposal(p.id, "accept")}
                              >
                                {isBusy ? <Loader2 size={11} className="spin" /> : <Check size={11} />}
                                <span>采纳</span>
                              </button>
                              <button
                                type="button"
                                className="pf-focus-inline-btn dismiss"
                                disabled={isBusy || reviewBusy}
                                onClick={() => void handleSingleProposal(p.id, "dismiss")}
                              >
                                <span>忽略</span>
                              </button>
                            </div>
                          )}
                        </div>

                        {(p.summary_zh || p.description) && (
                          <p className="pf-focus-prop-summary">{p.summary_zh || p.description}</p>
                        )}
                        {p.rationale_zh && (
                          <p className="pf-focus-prop-rationale">{p.rationale_zh}</p>
                        )}

                        {/* Scope Preview Row */}
                        <div className="pf-focus-scope-row">
                          <span className="pf-focus-scope-label">影响范围</span>
                          {noveltyPct > 0 && (
                            <span className="pf-meta-muted pf-focus-term-counts">
                              新趋势 {noveltyPct}%
                            </span>
                          )}
                          {p.status === "accepted" && (
                            <span className="pf-wl-status st-active">已采纳</span>
                          )}
                          {p.status === "dismissed" && (
                            <span className="pf-wl-status st-paused">已忽略</span>
                          )}
                          {p.proposal_type === "new_anti_rule" ? (
                            <span className="pf-focus-scope-pill warn">新增 {aiName} 语义屏蔽</span>
                          ) : (
                            <>
                              {p.arxiv_terms.length > 0 && (
                                <span
                                  className="pf-focus-scope-pill"
                                  title={`arXiv 检索词：${p.arxiv_terms.join(", ")}`}
                                >
                                  arXiv +{p.arxiv_terms.length} 词
                                </span>
                              )}
                              {p.x_query_terms.length > 0 && (
                                <span
                                  className="pf-focus-scope-pill"
                                  title={`X 话题检索：${p.x_query_terms.join(", ")}`}
                                >
                                  X +{p.x_query_terms.length} 话题
                                </span>
                              )}
                              <span className="pf-focus-scope-pill">Blog/X 语义纳入</span>
                            </>
                          )}
                          {p.aliases.slice(0, 6).map((alias) => (
                            <span key={alias} className="pf-tag">
                              {alias}
                            </span>
                          ))}
                        </div>

                        {/* Grounded Evidence Links */}
                        {p.evidence && p.evidence.length > 0 && (
                          <div className="pf-focus-evidence">
                            {p.evidence.slice(0, 3).map((ev, idx) => (
                              <a
                                key={`${ev.url}-${idx}`}
                                href={ev.url}
                                target="_blank"
                                rel="noreferrer"
                                className="pf-focus-evidence-link"
                                title={ev.note || ev.title}
                              >
                                <ExternalLink size={11} />
                                {ev.source && <span className="pf-focus-ev-src">{ev.source}</span>}
                                <span className="pf-focus-ev-title">{ev.title}</span>
                              </a>
                            ))}
                          </div>
                        )}
                      </div>
                    </article>
                  );
                })
              )}
            </div>

            {/* Sticky Bottom Batch Action Bar */}
            {proposalFilter === "pending" && proposals.length > 0 && (
              <div className="pf-focus-sticky-bar">
                <div className="pf-focus-sticky-left">
                  <button
                    type="button"
                    className="pf-focus-select-all"
                    onClick={handleToggleSelectAll}
                  >
                    <span className={`pf-focus-checkbox small ${allPendingSelected ? "checked" : ""}`}>
                      {allPendingSelected && <Check size={10} strokeWidth={3} />}
                    </span>
                    <span>{allPendingSelected ? "取消全选" : "全选"}</span>
                  </button>
                  <span className="pf-meta-muted">
                    已选 {selectedIds.size} / {proposals.length} 项
                  </span>
                </div>
                <div className="pf-focus-sticky-right">
                  <button
                    type="button"
                    className="pf-pill-btn"
                    disabled={selectedIds.size === 0 || reviewBusy}
                    onClick={() => void handleReviewBatch([], Array.from(selectedIds))}
                  >
                    忽略选中
                  </button>
                  <button
                    type="button"
                    className="pf-pill-btn ai"
                    disabled={selectedIds.size === 0 || reviewBusy}
                    onClick={() => void handleReviewBatch(Array.from(selectedIds), [])}
                  >
                    {reviewBusy ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
                    <span>采纳所选并更新抓取范围 ({selectedIds.size})</span>
                  </button>
                </div>
              </div>
            )}
          </>
        )}

        {/* TAB 2: Current Focus Directions & Anti-Interests */}
        {tab === "profile" && (
          <div className="pf-focus-scroll">
            {/* Inline Collapsible Add Focus Direction Form */}
            {showAddTopic && (
              <form className="pf-focus-form-card" onSubmit={(e) => void handleCreateTopic(e)}>
                <div className="pf-focus-form-head">
                  <strong>新增关注方向</strong>
                  <span className="pf-meta-muted">
                    输入可简略，提交后自动做一轮 {aiName} 语义、arXiv 与 X 检索词优化
                  </span>
                </div>
                <div className="pf-focus-form-row two">
                  <input
                    required
                    placeholder="方向名称（如 3DGS、触觉灵巧操作、VLA 后训练）"
                    value={newTopicName}
                    onChange={(e) => setNewTopicName(e.target.value)}
                  />
                  <select
                    aria-label="方向优先级分类"
                    value={newTopicCategory}
                    onChange={(e) => setNewTopicCategory(e.target.value as FocusTopic["category"])}
                  >
                    <option value="core">核心方向 (Core)</option>
                    <option value="emerging">前沿方向 (Emerging)</option>
                    <option value="adjacent">扩展相关 (Adjacent)</option>
                  </select>
                </div>
                <textarea
                  rows={2}
                  placeholder={`可选：用自然语言简述你关心的子方向或想法（如“关注 3DGS + agentic、物体移动、3DGS 转 mesh”），留空或写得笼统时 ${aiName} 会自动补全语义边界与英文检索词...`}
                  value={newTopicDesc}
                  onChange={(e) => setNewTopicDesc(e.target.value)}
                />
                <input
                  placeholder="可选：别名与相关术语（逗号分隔，留空自动扩展）"
                  value={newTopicAliases}
                  onChange={(e) => setNewTopicAliases(e.target.value)}
                />
                <div className="pf-focus-form-row two">
                  <input
                    placeholder={`可选：arXiv 检索词（留空由 ${aiName} 自动优化生成）`}
                    value={newTopicArxiv}
                    onChange={(e) => setNewTopicArxiv(e.target.value)}
                  />
                  <input
                    placeholder={`可选：X 话题查询词（留空由 ${aiName} 自动优化生成）`}
                    value={newTopicX}
                    onChange={(e) => setNewTopicX(e.target.value)}
                  />
                </div>

                {draftPreviewOpt && (
                  <div className="pf-focus-opt-inline-preview">
                    <div className="pf-focus-opt-inline-head">
                      <Sparkles size={12} />
                      <span>
                        {draftPreviewOpt.mode === "llm"
                          ? `${aiName} 预优化结果已填入表单，可微调后保存`
                          : "已按本地规则补全表单，可微调后保存"}
                      </span>
                    </div>
                    {draftPreviewOpt.summary_zh && (
                      <p className="pf-focus-opt-inline-text">{draftPreviewOpt.summary_zh}</p>
                    )}
                    {draftPreviewOpt.overlap_warnings_zh.length > 0 && (
                      <div className="pf-focus-opt-warn">
                        <AlertTriangle size={12} />
                        <span>{draftPreviewOpt.overlap_warnings_zh.join(" · ")}</span>
                      </div>
                    )}
                    {(draftPreviewOpt.arxiv_query_preview || draftPreviewOpt.x_query_preview) && (
                      <div className="pf-focus-opt-query-box compact">
                        {draftPreviewOpt.arxiv_query_preview && (
                          <div className="pf-focus-opt-query-line">
                            <span>arXiv</span>
                            <code>{draftPreviewOpt.arxiv_query_preview}</code>
                          </div>
                        )}
                        {draftPreviewOpt.x_query_preview && (
                          <div className="pf-focus-opt-query-line">
                            <span>X</span>
                            <code>{draftPreviewOpt.x_query_preview}</code>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                <div className="pf-focus-form-foot spread">
                  <label className="pf-focus-opt-toggle">
                    <input
                      type="checkbox"
                      checked={autoOptimizeOnCreate}
                      onChange={(e) => setAutoOptimizeOnCreate(e.target.checked)}
                    />
                    <span>提交时自动执行 {aiName} 语义与 arXiv/X 检索词优化</span>
                  </label>
                  <div className="pf-focus-form-foot-btns">
                    <button
                      type="button"
                      className="pf-pill-btn"
                      onClick={() => {
                        setShowAddTopic(false);
                        setDraftPreviewOpt(null);
                      }}
                    >
                      取消
                    </button>
                    <button
                      type="button"
                      className="pf-pill-btn"
                      disabled={!newTopicName.trim() || Boolean(busyKey)}
                      onClick={() => void handlePreviewOptimizeNewTopic()}
                      title={`先让 ${aiName} 优化语义描述、别名与 arXiv/X 检索词并预览微调`}
                    >
                      {busyKey === "preview-opt-new" ? (
                        <Loader2 size={12} className="spin" />
                      ) : (
                        <Wand2 size={12} />
                      )}
                      <span>
                        {busyKey === "preview-opt-new"
                          ? "预优化中..."
                          : draftPreviewOpt
                            ? "重新预优化"
                            : `${aiName} 预优化`}
                      </span>
                    </button>
                    <button
                      type="submit"
                      className="pf-pill-btn ai"
                      disabled={!newTopicName.trim() || Boolean(busyKey)}
                    >
                      {busyKey === "create-topic" ? (
                        <Loader2 size={13} className="spin" />
                      ) : autoOptimizeOnCreate ? (
                        <Sparkles size={13} />
                      ) : (
                        <Check size={13} />
                      )}
                      <span>
                        {busyKey === "create-topic"
                          ? autoOptimizeOnCreate
                            ? `${aiName} 语义优化中...`
                            : "保存中..."
                          : autoOptimizeOnCreate
                            ? "保存并 AI 优化"
                            : "保存并同步范围"}
                      </span>
                    </button>
                  </div>
                </div>
              </form>
            )}

            {/* Focus Topics List */}
            <section className="pf-focus-section">
              <div className="pf-focus-section-head">
                <h4>关注方向</h4>
                <span className="pf-meta-muted pf-focus-term-counts">
                  {activeTopicsCount}/{profile?.topics.length ?? 0}
                </span>
              </div>

              <div className="pf-focus-topic-list">
                {(profile?.topics || []).map((t) => {
                  const isEditing = editingTopicId === t.id;
                  const isConfirmingDel = confirmDeleteTopicId === t.id;
                  const isToggling = busyKey === `toggle-topic:${t.id}`;
                  const isDeleting = busyKey === `del-topic:${t.id}`;
                  const isOptimizing = busyKey === `opt-topic:${t.id}`;
                  const needsQueryOptimization =
                    t.active && (t.arxiv_terms.length === 0 || t.x_query_terms.length === 0);
                  return (
                    <div
                      key={t.id}
                      className={`pf-focus-topic-card ${t.active ? "" : "is-paused"}`}
                    >
                      <div className="pf-focus-topic-top">
                        <div className="pf-focus-topic-meta">
                          <strong>{t.name}</strong>
                          {!t.active && <span className="pf-wl-quiet-note">已暂停</span>}
                          {needsQueryOptimization && (
                            <button
                              type="button"
                              className="pf-focus-sparse-btn"
                              disabled={Boolean(busyKey)}
                              onClick={() => void handleOptimizeExistingTopic(t)}
                              title={`该方向缺少 arXiv 或 X 检索词，点击一键运行 ${aiName} 语义与检索词优化`}
                            >
                              {isOptimizing ? (
                                <Loader2 size={10} className="spin" />
                              ) : (
                                <Sparkles size={10} />
                              )}
                              <span>{isOptimizing ? "优化中..." : "一键 AI 优化检索词"}</span>
                            </button>
                          )}
                        </div>

                        <div className="pf-focus-topic-actions">
                          {isConfirmingDel ? (
                            <div className="pf-focus-del-confirm">
                              <span>确认删除？</span>
                              <button
                                type="button"
                                className="pf-focus-inline-btn danger"
                                disabled={isDeleting}
                                onClick={() => void handleDeleteTopic(t)}
                              >
                                {isDeleting ? <Loader2 size={11} className="spin" /> : "删除"}
                              </button>
                              <button
                                type="button"
                                className="pf-focus-inline-btn dismiss"
                                onClick={() => setConfirmDeleteTopicId(null)}
                              >
                                取消
                              </button>
                            </div>
                          ) : (
                            <>
                              <button
                                type="button"
                                className="pf-icon-btn"
                                aria-label={`AI 优化方向 ${t.name}`}
                                title={`${aiName} 语义、arXiv 与 X 检索词优化`}
                                disabled={Boolean(busyKey)}
                                onClick={() => void handleOptimizeExistingTopic(t)}
                              >
                                {isOptimizing ? (
                                  <Loader2 size={13} className="spin" />
                                ) : (
                                  <Sparkles size={13} />
                                )}
                              </button>
                              <button
                                type="button"
                                className="pf-icon-btn"
                                aria-label={`编辑方向 ${t.name}`}
                                title="编辑方向与检索词"
                                onClick={() =>
                                  isEditing ? setEditingTopicId(null) : startEditTopic(t)
                                }
                              >
                                <Pencil size={13} />
                              </button>
                              <button
                                type="button"
                                role="switch"
                                aria-checked={t.active}
                                aria-label={t.active ? `暂停方向 ${t.name}` : `启用方向 ${t.name}`}
                                title={t.active ? "点击暂停该方向" : "点击启用该方向"}
                                className={`pf-focus-switch ${t.active ? "on" : ""}`}
                                disabled={isToggling}
                                onClick={() => void handleToggleTopicActive(t)}
                              >
                                <span className="pf-focus-switch-thumb" />
                              </button>
                              <button
                                type="button"
                                className="pf-icon-btn"
                                aria-label={`删除方向 ${t.name}`}
                                title="删除方向"
                                onClick={() => setConfirmDeleteTopicId(t.id)}
                              >
                                <Trash2 size={13} />
                              </button>
                            </>
                          )}
                        </div>
                      </div>

                      {!isEditing ? (
                        <>
                          <p className="pf-focus-topic-desc">{t.description}</p>
                          {(t.arxiv_terms.length > 0 || t.x_query_terms.length > 0) && (
                            <div className="pf-focus-topic-queries">
                              {t.arxiv_terms.length > 0 && (
                                <span
                                  className="pf-focus-query-group"
                                  title={`arXiv 检索词：${t.arxiv_terms.join(" · ")}`}
                                >
                                  <span className="pf-focus-query-label">arXiv</span>
                                  {t.arxiv_terms.slice(0, 3).map((term) => (
                                    <span key={term} className="pf-focus-query-pill">
                                      {term}
                                    </span>
                                  ))}
                                  {t.arxiv_terms.length > 3 && (
                                    <span className="pf-meta-muted">+{t.arxiv_terms.length - 3}</span>
                                  )}
                                </span>
                              )}
                              {t.x_query_terms.length > 0 && (
                                <span
                                  className="pf-focus-query-group"
                                  title={`X 话题查询词：${t.x_query_terms.join(" · ")}`}
                                >
                                  <span className="pf-focus-query-label">X</span>
                                  {t.x_query_terms.slice(0, 3).map((term) => (
                                    <span key={term} className="pf-focus-query-pill x">
                                      {term}
                                    </span>
                                  ))}
                                  {t.x_query_terms.length > 3 && (
                                    <span className="pf-meta-muted">+{t.x_query_terms.length - 3}</span>
                                  )}
                                </span>
                              )}
                            </div>
                          )}
                          <div className="pf-focus-topic-foot">
                            <div className="pf-wl-tags">
                              {t.aliases.slice(0, 6).map((a) => (
                                <span key={a} className="pf-tag">
                                  {a}
                                </span>
                              ))}
                            </div>
                            <span className="pf-meta-muted pf-focus-term-counts">
                              {categoryLabel(t.category)} · {sourceOriginLabel(t.source)} · arXiv{" "}
                              {t.arxiv_terms.length} · X {t.x_query_terms.length}
                            </span>
                          </div>
                        </>
                      ) : (
                        <form
                          className="pf-focus-inline-edit"
                          onSubmit={(e) => void handleSaveTopicEdit(e, t.id)}
                        >
                          <div className="pf-focus-form-row two">
                            <input
                              required
                              value={editTopicName}
                              onChange={(e) => setEditTopicName(e.target.value)}
                              placeholder="方向名称"
                            />
                            <select
                              aria-label="编辑方向分类"
                              value={editTopicCategory}
                              onChange={(e) =>
                                setEditTopicCategory(e.target.value as FocusTopic["category"])
                              }
                            >
                              <option value="core">核心方向</option>
                              <option value="emerging">前沿方向</option>
                              <option value="adjacent">扩展相关</option>
                            </select>
                          </div>
                          <textarea
                            rows={2}
                            value={editTopicDesc}
                            onChange={(e) => setEditTopicDesc(e.target.value)}
                            placeholder="语义描述（可选，或点击下方 AI 优化自动生成）"
                          />
                          <input
                            value={editTopicAliases}
                            onChange={(e) => setEditTopicAliases(e.target.value)}
                            placeholder="别名（逗号分隔）"
                          />
                          <div className="pf-focus-form-row two">
                            <input
                              value={editTopicArxiv}
                              onChange={(e) => setEditTopicArxiv(e.target.value)}
                              placeholder="arXiv 检索词（逗号分隔）"
                            />
                            <input
                              value={editTopicX}
                              onChange={(e) => setEditTopicX(e.target.value)}
                              placeholder="X 话题检索词（逗号分隔）"
                            />
                          </div>
                          {editPreviewOpt && (
                            <div className="pf-focus-opt-inline-preview">
                              <div className="pf-focus-opt-inline-head">
                                <Sparkles size={12} />
                                <span>{editPreviewOpt.summary_zh || "已生成语义与检索词优化建议"}</span>
                              </div>
                            </div>
                          )}
                          <div className="pf-focus-form-foot">
                            <button
                              type="button"
                              className="pf-pill-btn"
                              disabled={!editTopicName.trim() || Boolean(busyKey)}
                              onClick={() => void handlePreviewOptimizeEditTopic(t.id)}
                            >
                              {busyKey === `preview-opt-edit:${t.id}` ? (
                                <Loader2 size={12} className="spin" />
                              ) : (
                                <Wand2 size={12} />
                              )}
                              <span>
                                {busyKey === `preview-opt-edit:${t.id}`
                                  ? "优化中..."
                                  : `${aiName} 优化语义与检索词`}
                              </span>
                            </button>
                            <button
                              type="button"
                              className="pf-pill-btn"
                              onClick={() => {
                                setEditingTopicId(null);
                                setEditPreviewOpt(null);
                              }}
                            >
                              取消
                            </button>
                            <button
                              type="submit"
                              className="pf-pill-btn ai"
                              disabled={!editTopicName.trim() || Boolean(busyKey)}
                            >
                              {busyKey === `edit-topic:${t.id}` && (
                                <Loader2 size={12} className="spin" />
                              )}
                              <span>保存并同步</span>
                            </button>
                          </div>
                        </form>
                      )}
                    </div>
                  );
                })}
                {(profile?.topics || []).length === 0 && !loading && (
                  <div className="pf-focus-empty compact">
                    <p>暂未配置关注方向，点击右上角「新增方向」开始定制研究范围。</p>
                  </div>
                )}
              </div>
            </section>

            {/* Anti-Interest Rules Section */}
            <section className="pf-focus-section pf-focus-anti-section">
              <div className="pf-focus-section-head">
                <div className="pf-focus-section-title-pair">
                  <h4 className="pf-focus-anti-heading">
                    <ShieldBan size={14} />
                    <span>屏蔽规则</span>
                  </h4>
                  <span className="pf-meta-muted pf-focus-term-counts">
                    {(profile?.anti_rules || []).filter((r) => r.active).length}/
                    {profile?.anti_rules.length ?? 0}
                  </span>
                </div>
                <button
                  type="button"
                  className="pf-pill-btn"
                  onClick={() => setShowAddAnti((v) => !v)}
                >
                  <Plus size={13} />
                  <span>{showAddAnti ? "收起" : "新增屏蔽规则"}</span>
                </button>
              </div>

              {showAddAnti && (
                <form
                  className="pf-focus-form-card compact"
                  onSubmit={(e) => void handleCreateAntiRule(e)}
                >
                  <input
                    required
                    placeholder="规则标签（如 Gaming / GeForce / DLSS 或 企业融资公关通稿）"
                    value={newAntiLabel}
                    onChange={(e) => setNewAntiLabel(e.target.value)}
                  />
                  <textarea
                    required
                    rows={2}
                    placeholder="描述应拦截的内容语义特征及需保留的例外场景..."
                    value={newAntiDesc}
                    onChange={(e) => setNewAntiDesc(e.target.value)}
                  />
                  <div className="pf-focus-form-foot">
                    <button
                      type="button"
                      className="pf-pill-btn"
                      onClick={() => setShowAddAnti(false)}
                    >
                      取消
                    </button>
                    <button
                      type="submit"
                      className="pf-pill-btn ai"
                      disabled={
                        !newAntiLabel.trim() || !newAntiDesc.trim() || busyKey === "create-anti"
                      }
                    >
                      {busyKey === "create-anti" && <Loader2 size={12} className="spin" />}
                      <span>添加规则</span>
                    </button>
                  </div>
                </form>
              )}

              <div className="pf-focus-anti-list">
                {(profile?.anti_rules || []).map((rule) => {
                  const isConfirmDel = confirmDeleteAntiId === rule.id;
                  return (
                    <div
                      key={rule.id}
                      className={`pf-focus-anti-row ${rule.active ? "" : "is-paused"}`}
                    >
                      <div className="pf-focus-anti-info">
                        <div className="pf-wl-name-line">
                          <strong>{rule.label}</strong>
                          {!rule.active && <span className="pf-wl-quiet-note">已停用</span>}
                        </div>
                        <p className="pf-focus-anti-desc">{rule.description}</p>
                      </div>
                      <div className="pf-focus-topic-actions">
                        {isConfirmDel ? (
                          <div className="pf-focus-del-confirm">
                            <button
                              type="button"
                              className="pf-focus-inline-btn danger"
                              disabled={busyKey === `del-anti:${rule.id}`}
                              onClick={() => void handleDeleteAntiRule(rule)}
                            >
                              删除
                            </button>
                            <button
                              type="button"
                              className="pf-focus-inline-btn dismiss"
                              onClick={() => setConfirmDeleteAntiId(null)}
                            >
                              取消
                            </button>
                          </div>
                        ) : (
                          <>
                            <button
                              type="button"
                              role="switch"
                              aria-checked={rule.active}
                              aria-label={rule.active ? `停用规则 ${rule.label}` : `启用规则 ${rule.label}`}
                              className={`pf-focus-switch ${rule.active ? "on" : ""}`}
                              disabled={busyKey === `toggle-anti:${rule.id}`}
                              onClick={() => void handleToggleAntiRule(rule)}
                            >
                              <span className="pf-focus-switch-thumb" />
                            </button>
                            <button
                              type="button"
                              className="pf-icon-btn"
                              aria-label={`删除屏蔽规则 ${rule.label}`}
                              title="删除规则"
                              onClick={() => setConfirmDeleteAntiId(rule.id)}
                            >
                              <Trash2 size={13} />
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </section>
          </div>
        )}

        {/* TAB 3: AI Semantic Audit Rejection Log */}
        {tab === "rejections" && (
          <>
            <div className="pf-wl-filters">
              <div className="pf-wl-chips">
                {REJECTION_SOURCE_FILTERS.map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    className={`pf-chip-btn ${rejectionFilter === f.id ? "active" : ""}`}
                    onClick={() => setRejectionFilter(f.id)}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="pf-focus-scroll">
              {rejections.length === 0 ? (
                <div className="pf-focus-empty">
                  <ShieldBan size={24} strokeWidth={1.5} />
                  <h4>该筛选下暂无语义拦截记录</h4>
                  <p>
                    当同步遇到明显偏题、营销通稿或导航页噪音时，{aiName} 会将其拦截并记录理由，确保你随时可审计和放行。
                  </p>
                </div>
              ) : (
                rejections.map((rej) => {
                  const badge = rejectionSourceBadge(rej);
                  const isRescuing = busyKey === `rescue:${rej.item_id}`;
                  return (
                    <article key={rej.item_id} className="pf-focus-rej-card">
                      <div className="pf-focus-rej-main">
                        <div className="pf-focus-rej-meta">
                          <span className="pf-focus-rej-src">
                            <span
                              className="pf-src-dot small"
                              style={{ background: badge.color }}
                            />
                            <span>{badge.label}</span>
                          </span>
                          {rej.matched_anti_rule && (
                            <span className="pf-chip amber">{rej.matched_anti_rule}</span>
                          )}
                          {rej.relevance_confidence > 0 && (
                            <span className="pf-meta-muted">
                              置信度 {formatNoveltyPercent(rej.relevance_confidence)}%
                            </span>
                          )}
                          {rej.rejected_at && (
                            <span className="pf-meta-muted">
                              {formatDateTime(rej.rejected_at)}
                            </span>
                          )}
                        </div>
                        <a
                          href={rej.canonical_url}
                          target="_blank"
                          rel="noreferrer"
                          className="pf-focus-rej-title"
                        >
                          <span>{rej.title}</span>
                          <ExternalLink size={12} />
                        </a>
                        <p className="pf-focus-rej-reason">{rej.reason}</p>
                      </div>
                      <div className="pf-focus-rej-actions">
                        <button
                          type="button"
                          className="pf-pill-btn"
                          disabled={isRescuing}
                          onClick={() => void handleRescueRejection(rej)}
                          title="将此条目从拦截记录中放行并重新收录进文献库"
                        >
                          {isRescuing ? (
                            <Loader2 size={12} className="spin" />
                          ) : (
                            <RotateCcw size={12} />
                          )}
                          <span>误杀放行</span>
                        </button>
                      </div>
                    </article>
                  );
                })
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
};

export default FocusTopicsModal;
