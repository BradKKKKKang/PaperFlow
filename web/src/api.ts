export type DiagramStyle = "paper-figure" | "sketchnote";
export type DiagramStatus = "none" | "pending" | "done" | "failed";

export interface ScoreBreakdown {
  tier?: string;
  auto_deep_read?: boolean;
  confidence?: number;
  one_line_rationale?: string;
  input_completeness?: string;
  cap_applied?: { triggered?: boolean; cap_value?: number | null; reason?: string | null };
  sub_scores?: Record<string, { score: number; justification?: string }>;
  red_flags?: Array<{ code: string; severity: string; note?: string }>;
  evidence_audit?: Record<string, string>;
  enrichment_sources?: string[];
  hf_urls?: string[];
}

export interface ResearchItem {
  id: string;
  source_type: string;
  source_name: string;
  title: string;
  authors: string[];
  abstract: string;
  published_at: string;
  canonical_url: string;
  arxiv_id?: string | null;
  pdf_url?: string | null;
  related_pdf_url?: string | null;
  github_urls: string[];
  categories: string[];
  upvotes: number;
  relevance_score: number;
  recommendation: "deep_read" | "skim" | "archive";
  tldr_zh: string;
  why_it_matters: string;
  tags: string[];
  score_breakdown?: ScoreBreakdown;
  tier2_status: "none" | "pending" | "done" | "failed";
  deep_summary_md: string;
  diagram_svg?: string;
  diagram_style?: DiagramStyle;
  diagram_status?: DiagramStatus;
  diagram_updated_at?: string;
  read_status: "unread" | "reading" | "read" | "starred" | "dismissed";
  quick_notes: string;
  notion_url: string;
  obsidian_rel_path: string;
  created_at?: string;
  updated_at?: string;
}

export type SourceGroup = "arxiv" | "x" | "huggingface" | "github" | "blog" | "else";

export interface SourceDetail {
  name: string;
  source_type: string;
  group: SourceGroup;
  count: number;
  unread: number;
  avg_score: number;
  latest_published_at: string;
}

export interface LLMInfo {
  provider: string;
  display_name: string;
  short_label: string;
  tier1_model: string;
  tier2_model: string;
  deep_model: string;
  heavy_label: string;
  configured: boolean;
  auth_mode: "cli" | "api" | "none";
}

export type StorageMode = "local" | "local_with_gdrive";

export interface AppSettingsSummary {
  onboarding_completed: boolean;
  pet_enabled: boolean;
  x_enabled: boolean;
  rsshub_configured: boolean;
  x_api_configured: boolean;
  storage_mode?: StorageMode;
  gdrive_configured?: boolean;
}

export interface HealthInfo {
  status: string;
  ui_version?: string;
  llm_provider: string;
  embedding_provider: string;
  chunks: number;
  llm?: LLMInfo;
  app_settings?: AppSettingsSummary;
  stats: {
    total_items: number;
    deep_summarized: number;
    diagrams_generated?: number;
    unread: number;
    starred: number;
    unscored?: number;
    by_source: Record<string, number>;
    source_details?: SourceDetail[];
  };
  queue?: {
    state: string;
    paused: boolean;
    pending_count: number;
    active_count: number;
  };
  watchlist?: {
    total: number;
    active: number;
    pinned_ids?: string[];
    x_api_configured: boolean;
    rsshub_configured: boolean;
  };
  interests?: {
    profile_version: number;
    active_topics_count: number;
    pending_proposals_count: number;
    latest_run_id: string;
    latest_run_at: string;
    top_pending_names: string[];
  };
  connectors: {
    notion_configured: boolean;
    obsidian_vault: string;
  };
}

export interface QueueActiveItem {
  item_id: string;
  title: string;
  source_name: string;
  relevance_score: number;
  priority: number;
  stage: "deep_read" | "diagram" | string;
  use_heavy_model: boolean;
  worker_id: string;
  started_at: string;
  elapsed_sec: number;
}

export interface QueueStatus {
  enabled: boolean;
  state: "running" | "idle" | "paused" | "rate_limited" | "waiting_provider" | "stopped";
  running: boolean;
  paused: boolean;
  pause_reason: string;
  llm_provider: string;
  provider_ready: boolean;
  diagram_hook_attached: boolean;
  concurrency: number;
  active_count: number;
  active_item: QueueActiveItem | null;
  pending_count: number;
  completed_count: number;
  failed_count: number;
  counts: {
    queued: number;
    running: number;
    done: number;
    failed: number;
    pending_total: number;
    unprocessed_in_db: number;
    deep_summarized_total: number;
    library_total: number;
  };
  rate_limit: {
    max_per_hour: number;
    used_last_hour: number;
    remaining_this_hour: number;
    rate_limited: boolean;
    next_slot_at: string | null;
  };
  throughput: {
    avg_duration_sec: number | null;
    eta_sec: number | null;
  };
  queued_ids: string[];
  upcoming: Array<{
    item_id: string;
    title: string;
    source_name: string;
    relevance_score: number;
    priority: number;
  }>;
  recent_errors: Array<{
    item_id: string;
    title: string;
    stage: string;
    error: string;
    finished_at: string;
  }>;
}

export interface WatchlistSource {
  id: string;
  name: string;
  kind: string;
  url: string;
  handle: string;
  topics: string[];
  trust_score: number;
  signal_rate: number;
  items_fetched: number;
  high_signal_items: number;
  consecutive_failures: number;
  last_error: string;
  status: "active" | "candidate" | "paused" | "pruned";
  pinned: boolean;
  discovered_from: string;
  notes: string;
}

export interface EvolutionEvent {
  id?: number;
  run_id: string;
  timestamp: string;
  action: string;
  source_id: string;
  source_name: string;
  previous_status: string;
  new_status: string;
  reason: string;
}

export interface FocusTopic {
  id: string;
  name: string;
  description: string;
  aliases: string[];
  arxiv_terms: string[];
  x_query_terms: string[];
  category: "core" | "emerging" | "adjacent";
  active: boolean;
  source: string;
  created_at: string;
  updated_at: string;
}

export interface AntiInterestRule {
  id: string;
  label: string;
  description: string;
  active: boolean;
  source: string;
  created_at: string;
}

export interface ProposalEvidence {
  title: string;
  url: string;
  source: string;
  note: string;
}

export interface TopicProposal {
  id: string;
  run_id: string;
  topic_slug: string;
  name: string;
  proposal_type: "new_topic" | "expand_aliases" | "new_anti_rule";
  target_topic_id: string;
  summary_zh: string;
  rationale_zh: string;
  description: string;
  aliases: string[];
  arxiv_terms: string[];
  x_query_terms: string[];
  evidence: ProposalEvidence[];
  novelty_score: number;
  status: "pending" | "accepted" | "dismissed";
  created_at: string;
  reviewed_at: string;
}

export interface TopicDiscoveryRun {
  run_id: string;
  started_at: string;
  finished_at: string;
  status: string;
  sources_scanned: number;
  proposals_created: number;
  summary_zh: string;
  llm_provider: string;
  error: string;
}

export interface FocusProfileResponse {
  profile_version: number;
  topics: FocusTopic[];
  anti_rules: AntiInterestRule[];
  schedule: {
    cron: string;
    timezone: string;
    next_run_at: string;
    last_run: TopicDiscoveryRun | null;
  };
  pending_proposals_count: number;
}

export interface ScreenedRejection {
  item_id: string;
  canonical_url: string;
  source_type: string;
  source_name: string;
  title: string;
  reason: string;
  matched_anti_rule: string;
  relevance_confidence: number;
  profile_version: number;
  rejected_at: string;
}

export interface ScopeSyncResult {
  x_topics_created?: string[];
  x_topics_updated?: string[];
  x_topics_paused?: string[];
  arxiv_query_count?: number;
  config_synced?: boolean;
}

export interface TopicOptimizationReport {
  optimized: boolean;
  mode: "llm" | "heuristic" | "skipped";
  provider: string;
  summary_zh: string;
  changes_zh: string[];
  overlap_warnings_zh: string[];
  suggested_anti_hints_zh: string[];
  arxiv_query_preview: string;
  x_query_preview: string;
  original?: Record<string, unknown>;
  warning?: string;
}

export interface SearchHit {
  item_id: string;
  title: string;
  source_name: string;
  score: number;
  snippet: string;
  section_title: string;
  item?: ResearchItem;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  scope: "paper" | "library";
  sources?: SearchHit[];
}

export interface AppSettingsResponse {
  onboarding_completed: boolean;
  pet_enabled: boolean;
  x_enabled: boolean;
  llm: {
    requested_provider: string;
    active_provider: string;
    display_name: string;
    short_label: string;
    heavy_label: string;
    tier1_model: string;
    tier2_model: string;
    deep_model: string;
    openai_base_url: string;
    cli_bin: string;
    has_openai_key: boolean;
    has_anthropic_key: boolean;
    has_gemini_key: boolean;
    masked_keys: { openai: string; anthropic: string; gemini: string };
    configured: boolean;
    auth_mode: "cli" | "api" | "none";
  };
  x: {
    enabled: boolean;
    rsshub_base_url: string;
    has_x_bearer_token: boolean;
    rsshub_token_configured: boolean;
  };
  storage: {
    mode: StorageMode;
    data_dir: string;
    sqlite_path: string;
    lancedb_dir: string;
    archive_dir: string;
    gdrive_rclone_remote: string;
    gdrive_configured: boolean;
  };
}

export interface DetectedCLI {
  installed: boolean;
  path: string;
  display_path?: string;
  hint: string;
  logged_in?: boolean | null;
  auth_detail?: string;
  can_auto_auth?: boolean;
  can_auto_install?: boolean;
  install_cmd?: string;
}

export interface DetectedEnvResponse {
  clis: Record<string, DetectedCLI>;
  docker_installed: boolean;
  rclone_installed?: boolean;
  rsshub_reachable: boolean;
  rsshub_token_configured: boolean;
  rsshub_base_url: string;
}

export interface LLMTestResult {
  ok: boolean;
  provider: string;
  display_name: string;
  latency_ms: number;
  reply: string;
  error: string;
  need_auth?: boolean;
  need_install?: boolean;
}

export interface CLIAuthSessionResponse {
  session_id: string;
  provider: string;
  kind: "auth" | "install";
  status:
    | "starting"
    | "awaiting_browser"
    | "awaiting_code"
    | "installing"
    | "succeeded"
    | "failed"
    | "cancelled";
  auth_url: string;
  callback_url?: string;
  device_code: string;
  needs_code_input: boolean;
  message: string;
  error: string;
  output_tail: string;
  logged_in: boolean | null;
  auth_detail: string;
  cli_path: string;
}

export interface RSSHubConfigureResult {
  ok: boolean;
  rsshub_reachable: boolean;
  rsshub_token_configured: boolean;
  x_enabled: boolean;
  message: string;
  docker_output?: string;
}

declare global {
  interface Window {
    paperflowDesktop?: {
      isDesktop: boolean;
      platform: string;
      apiBaseUrl?: string;
      apiToken?: string;
      openDataDir?: () => Promise<{ ok: boolean }>;
      openExternal?: (url: string) => Promise<void>;
    };
  }
}

function getDesktopRuntime(): { baseUrl: string; token: string } {
  if (typeof window === "undefined") {
    return { baseUrl: "", token: "" };
  }
  const bridge = window.paperflowDesktop;
  const baseUrl = (bridge?.apiBaseUrl || "").replace(/\/+$/, "");
  const token = bridge?.apiToken || "";
  return { baseUrl, token };
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const { baseUrl, token } = getDesktopRuntime();
  const fullUrl = /^https?:\/\//i.test(url) ? url : `${baseUrl}${url}`;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string> | undefined) || {}),
  };
  if (token) {
    headers["X-PaperFlow-Token"] = token;
  }
  const resp = await fetch(fullUrl, {
    ...init,
    headers,
  });
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      msg = data.detail || JSON.stringify(data);
    } catch {
      msg = (await resp.text()) || msg;
    }
    throw new Error(msg);
  }
  return resp.json() as Promise<T>;
}

export const api = {
  health: () => req<HealthInfo>("/api/health"),
  latestDigest: (sortBy?: string) =>
    req<{ digest: { date: string; stats: Record<string, unknown> } | null; items: ResearchItem[] }>(
      `/api/digests/latest${sortBy ? `?sort_by=${encodeURIComponent(sortBy)}` : ""}`
    ),
  items: (params: Record<string, string>) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== "" && v !== "all")
    ).toString();
    return req<ResearchItem[]>(`/api/items${qs ? `?${qs}` : ""}`);
  },
  getItem: (id: string) => req<ResearchItem>(`/api/items/${encodeURIComponent(id)}`),
  search: (q: string) => req<SearchHit[]>(`/api/search?q=${encodeURIComponent(q)}&limit=25`),
  patchItem: (id: string, data: Partial<ResearchItem>) =>
    req<ResearchItem>(`/api/items/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  deepRead: (id: string, heavy = false, asyncMode = true) =>
    req<{ queued?: boolean; item?: ResearchItem } & Partial<ResearchItem>>(
      `/api/items/${encodeURIComponent(id)}/deep-read`,
      {
        method: "POST",
        body: JSON.stringify({ heavy_model: heavy, force: true, async_mode: asyncMode }),
      }
    ),
  generateDiagram: (
    id: string,
    style: DiagramStyle = "paper-figure",
    options?: { force?: boolean; tier?: "tier1" | "tier2" | "deep" }
  ) =>
    req<ResearchItem>(`/api/items/${encodeURIComponent(id)}/diagram`, {
      method: "POST",
      body: JSON.stringify({
        style,
        force: options?.force ?? false,
        tier: options?.tier ?? "tier2",
      }),
    }),
  rescore: (limit = 16, sortBy: "published" | "score" = "published") =>
    req<{ requested: number; updated: number; llm_provider: string }>("/api/items/rescore", {
      method: "POST",
      body: JSON.stringify({ limit, only_placeholders: true, sort_by: sortBy }),
    }),
  rescoreItem: (id: string) =>
    req<ResearchItem>(`/api/items/${encodeURIComponent(id)}/rescore`, {
      method: "POST",
    }),
  exportNote: (id: string, target: "obsidian" | "notion") =>
    req<Record<string, string>>(`/api/items/${encodeURIComponent(id)}/export/${target}`, {
      method: "POST",
    }),
  runIngest: (maxNew?: number) =>
    req<Record<string, unknown>>("/api/ingest/run?sync=true", {
      method: "POST",
      body: JSON.stringify({ max_new_items: maxNew ?? null, auto_deep_read: false }),
    }),
  addUrl: (url: string, deepRead = false) =>
    req<ResearchItem>("/api/ingest/url", {
      method: "POST",
      body: JSON.stringify({ url, deep_read: deepRead }),
    }),
  ask: (payload: {
    question: string;
    scope: "library" | "paper";
    item_id?: string;
    history?: { role: string; content: string }[];
  }) =>
    req<{ answer: string; scope: "library" | "paper"; sources: SearchHit[] }>("/api/ask", {
      method: "POST",
      body: JSON.stringify({ ...payload, top_k: 8 }),
    }),

  // Queue APIs
  queueStatus: () => req<QueueStatus>("/api/queue/status"),
  pauseQueue: (reason?: string) =>
    req<QueueStatus>("/api/queue/pause", {
      method: "POST",
      body: JSON.stringify(reason ? { reason } : {}),
    }),
  resumeQueue: () =>
    req<QueueStatus>("/api/queue/resume", {
      method: "POST",
      body: JSON.stringify({ clear_backoff: true }),
    }),
  enqueueAll: (opts?: { min_score?: number; include_failed?: boolean }) =>
    req<Record<string, unknown>>("/api/queue/enqueue-all", {
      method: "POST",
      body: JSON.stringify(opts || {}),
    }),
  bumpQueueItem: (id: string, heavy = false, force = false) =>
    req<Record<string, unknown>>(`/api/queue/bump/${encodeURIComponent(id)}`, {
      method: "POST",
      body: JSON.stringify({ heavy_model: heavy, force, async_mode: true }),
    }),
  clearQueue: () =>
    req<{ cleared: number; cleared_ids: string[]; status: QueueStatus }>("/api/queue/clear", {
      method: "POST",
    }),

  // Watchlist APIs
  watchlist: (params?: { status?: string; kind?: string }) => {
    const qs = new URLSearchParams(
      Object.entries(params || {}).filter(([, v]) => v && v !== "all") as [string, string][]
    ).toString();
    return req<WatchlistSource[]>(`/api/watchlist${qs ? `?${qs}` : ""}`);
  },
  addWatchlistSource: (payload: {
    name: string;
    kind: string;
    url: string;
    handle?: string;
    topics?: string[];
    pinned?: boolean;
  }) =>
    req<{ source: WatchlistSource; health: Record<string, unknown> }>("/api/watchlist", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  patchWatchlistSource: (id: string, data: Partial<WatchlistSource>) =>
    req<WatchlistSource>(`/api/watchlist/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  evolveWatchlist: (dryRun = false) =>
    req<Record<string, unknown>>("/api/watchlist/evolve", {
      method: "POST",
      body: JSON.stringify({ dry_run: dryRun }),
    }),
  watchlistLog: (limit = 40) => req<EvolutionEvent[]>(`/api/watchlist/evolution-log?limit=${limit}`),

  // Focus Directions & Weekly Topic Discovery APIs
  focusProfile: () => req<FocusProfileResponse>("/api/interests/profile"),
  optimizeFocusTopicDraft: (payload: {
    id?: string;
    name: string;
    description?: string;
    aliases?: string[];
    arxiv_terms?: string[];
    x_query_terms?: string[];
    category?: "core" | "emerging" | "adjacent";
    active?: boolean;
  }) =>
    req<{ topic: FocusTopic; optimization: TopicOptimizationReport }>(
      "/api/interests/topics/optimize",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  createFocusTopic: (payload: {
    name: string;
    description?: string;
    aliases?: string[];
    arxiv_terms?: string[];
    x_query_terms?: string[];
    category?: "core" | "emerging" | "adjacent";
    auto_optimize?: boolean;
  }) =>
    req<{
      topic: FocusTopic;
      profile_version: number;
      scope_sync: ScopeSyncResult;
      optimization?: TopicOptimizationReport;
    }>("/api/interests/topics", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  optimizeFocusTopic: (
    id: string,
    payload?: {
      name?: string;
      description?: string;
      aliases?: string[];
      arxiv_terms?: string[];
      x_query_terms?: string[];
      category?: "core" | "emerging" | "adjacent";
      active?: boolean;
    }
  ) =>
    req<{
      topic: FocusTopic;
      profile_version: number;
      scope_sync: ScopeSyncResult;
      optimization: TopicOptimizationReport;
    }>(`/api/interests/topics/${encodeURIComponent(id)}/optimize`, {
      method: "POST",
      body: JSON.stringify(payload || {}),
    }),
  patchFocusTopic: (id: string, data: Partial<FocusTopic> & { auto_optimize?: boolean }) =>
    req<{
      topic: FocusTopic;
      profile_version: number;
      scope_sync: ScopeSyncResult;
      optimization?: TopicOptimizationReport;
    }>(`/api/interests/topics/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    }),
  deleteFocusTopic: (id: string) =>
    req<{ deleted: boolean; profile_version: number; scope_sync: ScopeSyncResult }>(
      `/api/interests/topics/${encodeURIComponent(id)}`,
      {
        method: "DELETE",
      }
    ),
  createAntiRule: (payload: { label: string; description: string }) =>
    req<{ rule: AntiInterestRule; profile_version: number }>("/api/interests/anti-rules", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  patchAntiRule: (id: string, data: Partial<AntiInterestRule>) =>
    req<{ rule: AntiInterestRule; profile_version: number }>(
      `/api/interests/anti-rules/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        body: JSON.stringify(data),
      }
    ),
  deleteAntiRule: (id: string) =>
    req<{ deleted: boolean; profile_version: number }>(
      `/api/interests/anti-rules/${encodeURIComponent(id)}`,
      {
        method: "DELETE",
      }
    ),
  topicProposals: (
    status: "pending" | "accepted" | "dismissed" | "all" = "pending",
    limit = 50
  ) =>
    req<TopicProposal[]>(
      `/api/interests/proposals?status=${encodeURIComponent(status)}&limit=${limit}`
    ),
  discoverTopics: (opts?: { force?: boolean; max_proposals?: number }) =>
    req<{ run: TopicDiscoveryRun; proposals: TopicProposal[] }>("/api/interests/discover", {
      method: "POST",
      body: JSON.stringify(opts || { force: true }),
    }),
  reviewProposals: (payload: { accept_ids: string[]; dismiss_ids: string[] }) =>
    req<{
      accepted: string[];
      dismissed: string[];
      profile_version: number;
      scope_sync: ScopeSyncResult;
      pending_proposals_count: number;
    }>("/api/interests/proposals/review", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  screenedRejections: (params?: { limit?: number; source_type?: string }) => {
    const qs = new URLSearchParams();
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.source_type && params.source_type !== "all") {
      qs.set("source_type", params.source_type);
    }
    const query = qs.toString();
    return req<ScreenedRejection[]>(`/api/interests/rejections${query ? `?${query}` : ""}`);
  },
  rescueRejection: (itemId: string, ingest = true) =>
    req<{ rescued: boolean; item: ResearchItem | null }>(
      `/api/interests/rejections/${encodeURIComponent(itemId)}/rescue`,
      {
        method: "POST",
        body: JSON.stringify({ ingest }),
      }
    ),

  // App Settings, Multi-Provider LLM & Onboarding APIs
  appSettings: () => req<AppSettingsResponse>("/api/settings/app"),
  detectEnv: () => req<DetectedEnvResponse>("/api/settings/detect"),
  saveLLMSettings: (payload: {
    provider: string;
    api_key?: string;
    base_url?: string;
    cli_bin?: string;
    tier1_model?: string;
    tier2_model?: string;
    deep_model?: string;
  }) =>
    req<{ ok: boolean; llm: LLMInfo; auth?: { logged_in: boolean | null; auth_detail: string } }>(
      "/api/settings/llm",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  testLLMConnection: (payload?: {
    provider?: string;
    api_key?: string;
    base_url?: string;
    cli_bin?: string;
    tier1_model?: string;
    tier2_model?: string;
    deep_model?: string;
  }) =>
    req<LLMTestResult>("/api/settings/llm/test", {
      method: "POST",
      body: JSON.stringify(payload || {}),
    }),
  startCLIAuth: (payload: {
    provider: string;
    cli_bin?: string;
    force_reauth?: boolean;
    method?: "browser" | "device_auth";
  }) =>
    req<CLIAuthSessionResponse>("/api/settings/llm/auth/start", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getCLIAuthStatus: (sessionId: string) =>
    req<CLIAuthSessionResponse>(`/api/settings/llm/auth/${encodeURIComponent(sessionId)}`),
  submitCLIAuthInput: (sessionId: string, code: string) =>
    req<CLIAuthSessionResponse>(`/api/settings/llm/auth/${encodeURIComponent(sessionId)}/input`, {
      method: "POST",
      body: JSON.stringify({ code }),
    }),
  cancelCLIAuth: (sessionId: string) =>
    req<CLIAuthSessionResponse>(`/api/settings/llm/auth/${encodeURIComponent(sessionId)}/cancel`, {
      method: "POST",
    }),
  startCLIInstall: (provider: string) =>
    req<CLIAuthSessionResponse>("/api/settings/llm/cli/install", {
      method: "POST",
      body: JSON.stringify({ provider }),
    }),
  getCLIInstallStatus: (sessionId: string) =>
    req<CLIAuthSessionResponse>(`/api/settings/llm/cli/install/${encodeURIComponent(sessionId)}`),
  savePreferences: (payload: {
    pet_enabled?: boolean;
    x_enabled?: boolean;
    onboarding_completed?: boolean;
  }) =>
    req<{ ok: boolean; app_settings: AppSettingsSummary }>("/api/settings/preferences", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  saveStorageSettings: (payload: { mode: StorageMode; gdrive_rclone_remote?: string }) =>
    req<{
      ok: boolean;
      storage: AppSettingsResponse["storage"];
      app_settings: AppSettingsSummary;
    }>("/api/settings/storage", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  syncGdrive: (dryRun = true) =>
    req<{ ok: boolean; remote?: string; snapshot?: string | null; reason?: string; stdout?: string; stderr?: string }>(
      `/api/sync/gdrive?dry_run=${dryRun ? "true" : "false"}`,
      { method: "POST" }
    ),
  configureRSSHub: (payload: {
    auth_token?: string;
    proxy_uri?: string;
    rsshub_base_url?: string;
    start_docker?: boolean;
    x_bearer_token?: string;
    x_enabled?: boolean;
  }) =>
    req<RSSHubConfigureResult>("/api/settings/rsshub/configure", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  completeOnboarding: (payload: { pet_enabled?: boolean; x_enabled?: boolean }) =>
    req<{ ok: boolean; app_settings: AppSettingsSummary }>("/api/settings/complete-onboarding", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
