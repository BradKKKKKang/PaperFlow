import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Cloud,
  Copy,
  Cpu,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  HardDrive,
  KeyRound,
  Loader2,
  LogIn,
  Radio,
  RefreshCw,
  Send,
  Server,
  Settings,
  Smile,
  Sparkles,
  Terminal,
  X,
  Zap,
} from "lucide-react";
import {
  api,
  AppSettingsResponse,
  AppSettingsSummary,
  CLIAuthSessionResponse,
  DetectedEnvResponse,
  LLMTestResult,
  RSSHubConfigureResult,
  StorageMode,
} from "../api";

export interface OnboardingModalProps {
  open: boolean;
  isFirstRun: boolean;
  onClose: () => void;
  onNotify: (text: string, kind?: "ok" | "err") => void;
  onSettingsChanged: (next?: Partial<AppSettingsSummary>) => void;
  onTriggerSync?: () => void;
}

type WizardStep = 1 | 2 | 3;
type LLMModeTab = "cli" | "api" | "auto";

interface CLIProviderMeta {
  id: string;
  name: string;
  loginCmd: string;
  installHint: string;
  supportsDeviceAuth?: boolean;
}

interface APIProviderMeta {
  id: string;
  name: string;
  subtitle: string;
  keyKind: "openai" | "anthropic" | "gemini";
  keyPlaceholder: string;
  keyUrl?: string;
  modelPresets: string[];
  modelPlaceholder: string;
}

const CLI_PROVIDERS: ReadonlyArray<CLIProviderMeta> = [
  {
    id: "claude_code",
    name: "Claude Code",
    loginCmd: "claude auth login",
    installHint: "点击「验证登录」自动拉起 Claude 授权页面",
  },
  {
    id: "codex_cli",
    name: "Codex CLI",
    loginCmd: "codex login",
    installHint: "点击「验证登录」自动拉起 ChatGPT / OpenAI 授权页面",
    supportsDeviceAuth: true,
  },
  {
    id: "gemini_cli",
    name: "Gemini CLI",
    loginCmd: "gemini",
    installHint: "点击「验证登录」自动拉起 Google 账号授权页面",
  },
  {
    id: "agy_cli",
    name: "Antigravity CLI",
    loginCmd: "agy",
    installHint: "点击「验证登录」自动拉起 Google OAuth 授权页面",
  },
];

const API_PROVIDERS: ReadonlyArray<APIProviderMeta> = [
  {
    id: "openai_api",
    name: "OpenAI API",
    subtitle: "GPT-4.1 · o4-mini",
    keyKind: "openai",
    keyPlaceholder: "sk-proj-...",
    keyUrl: "https://platform.openai.com/api-keys",
    modelPresets: ["gpt-4.1-mini", "gpt-4.1", "o4-mini"],
    modelPlaceholder: "默认",
  },
  {
    id: "anthropic_api",
    name: "Anthropic API",
    subtitle: "Claude Sonnet · Opus",
    keyKind: "anthropic",
    keyPlaceholder: "sk-ant-...",
    keyUrl: "https://console.anthropic.com/settings/keys",
    modelPresets: ["claude-sonnet-4-5", "claude-opus-4-1"],
    modelPlaceholder: "默认",
  },
  {
    id: "gemini_api",
    name: "Gemini API",
    subtitle: "Gemini 2.5 Flash · Pro",
    keyKind: "gemini",
    keyPlaceholder: "AIza...",
    keyUrl: "https://aistudio.google.com/apikey",
    modelPresets: ["gemini-2.5-flash", "gemini-2.5-pro"],
    modelPlaceholder: "默认",
  },
  {
    id: "openai_compatible",
    name: "OpenAI 兼容接口",
    subtitle: "Ollama · DeepSeek · OpenRouter",
    keyKind: "openai",
    keyPlaceholder: "可选（本地模型留空）",
    modelPresets: [],
    modelPlaceholder: "qwen2.5:14b / deepseek-chat",
  },
];

const COMPAT_PRESETS: ReadonlyArray<{
  id: string;
  label: string;
  baseUrl: string;
  model: string;
  keyUrl?: string;
}> = [
  {
    id: "ollama",
    label: "Ollama",
    baseUrl: "http://127.0.0.1:11434/v1",
    model: "qwen2.5:14b",
  },
  {
    id: "deepseek",
    label: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    keyUrl: "https://platform.deepseek.com/api_keys",
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    model: "anthropic/claude-sonnet-4",
    keyUrl: "https://openrouter.ai/keys",
  },
];

const CLI_IDS = new Set(CLI_PROVIDERS.map((p) => p.id));
const API_IDS = new Set(API_PROVIDERS.map((p) => p.id));

function openExternalAuthUrl(url: string): boolean {
  if (!url) return false;
  if (typeof window !== "undefined" && window.paperflowDesktop?.openExternal) {
    void window.paperflowDesktop.openExternal(url);
    return true;
  }
  const win = window.open(url, "_blank", "noopener,noreferrer");
  return Boolean(win);
}

async function copyTextSafe(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fallback to execCommand when Clipboard API is unavailable
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    ta.style.pointerEvents = "none";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

function isRemoteBrowserClient(): boolean {
  if (typeof window === "undefined") return false;
  if (window.paperflowDesktop?.isDesktop) return false;
  const host = (window.location.hostname || "").toLowerCase();
  if (!host) return false;
  return !["127.0.0.1", "localhost", "::1", "[::1]"].includes(host);
}

function inferModeFromProvider(provider?: string): LLMModeTab {
  if (!provider || provider === "auto" || provider === "heuristic") return "auto";
  if (CLI_IDS.has(provider)) return "cli";
  if (API_IDS.has(provider)) return "api";
  return "auto";
}

export const OnboardingModal: React.FC<OnboardingModalProps> = ({
  open,
  isFirstRun,
  onClose,
  onNotify,
  onSettingsChanged,
  onTriggerSync,
}) => {
  const [step, setStep] = useState<WizardStep>(1);
  const [loading, setLoading] = useState(false);
  const [detecting, setDetecting] = useState(false);

  const [settings, setSettings] = useState<AppSettingsResponse | null>(null);
  const [detect, setDetect] = useState<DetectedEnvResponse | null>(null);

  // Step 1: LLM Provider state
  const [modeTab, setModeTab] = useState<LLMModeTab>("cli");
  const [selectedProvider, setSelectedProvider] = useState<string>("auto");
  const [initialProvider, setInitialProvider] = useState<string>("auto");
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [showApiKey, setShowApiKey] = useState(false);
  const [baseUrlInput, setBaseUrlInput] = useState("");
  const [compatModelInput, setCompatModelInput] = useState("");
  const [cliBinInput, setCliBinInput] = useState("");
  const [tier1ModelInput, setTier1ModelInput] = useState("");
  const [tier2ModelInput, setTier2ModelInput] = useState("");
  const [deepModelInput, setDeepModelInput] = useState("");
  const [showAdvancedLLM, setShowAdvancedLLM] = useState(false);
  const [llmDirty, setLlmDirty] = useState(false);
  const [savingLLM, setSavingLLM] = useState(false);
  const [testingLLM, setTestingLLM] = useState(false);
  const [testResult, setTestResult] = useState<LLMTestResult | null>(null);

  // Step 1: Interactive CLI Auto-Auth & One-Click Install state
  const [authSession, setAuthSession] = useState<CLIAuthSessionResponse | null>(null);
  const [authLoading, setAuthLoading] = useState(false);
  const [authCodeInput, setAuthCodeInput] = useState("");
  const [submittingAuthCode, setSubmittingAuthCode] = useState(false);
  const [showCallbackPaste, setShowCallbackPaste] = useState(false);
  const [popupBlocked, setPopupBlocked] = useState(false);
  const pollTimerRef = useRef<number | null>(null);
  const pollFailCountRef = useRef<number>(0);
  const openedAuthUrlRef = useRef<string>("");
  const activeSessionRef = useRef<CLIAuthSessionResponse | null>(null);

  // Stable prop & lifecycle refs so parent background polls (queue/health/toast) never reset the modal or kill CLI OAuth
  const onNotifyRef = useRef(onNotify);
  onNotifyRef.current = onNotify;
  const onSettingsChangedRef = useRef(onSettingsChanged);
  onSettingsChangedRef.current = onSettingsChanged;
  const isFirstRunRef = useRef(isFirstRun);
  isFirstRunRef.current = isFirstRun;
  const wasOpenRef = useRef(false);
  const openEpochRef = useRef(0);
  const userTouchedLLMRef = useRef(false);
  const userTouchedStorageRef = useRef(false);
  const userTouchedXRef = useRef(false);

  // Step 2: Local storage & Desktop Pet state
  const [petEnabled, setPetEnabled] = useState<boolean>(true);
  const [savingPet, setSavingPet] = useState(false);
  const [storageMode, setStorageMode] = useState<StorageMode>("local");
  const [gdriveRemote, setGdriveRemote] = useState("");
  const [savingStorage, setSavingStorage] = useState(false);
  const [syncingDrive, setSyncingDrive] = useState(false);
  const [storageResult, setStorageResult] = useState<{ ok: boolean; message: string } | null>(null);

  // Step 3: X & RSSHub state
  const [xEnabled, setXEnabled] = useState<boolean>(true);
  const [savingXToggle, setSavingXToggle] = useState(false);
  const [xAuthToken, setXAuthToken] = useState("");
  const [showXToken, setShowXToken] = useState(false);
  const [proxyUri, setProxyUri] = useState("");
  const [rsshubBaseUrl, setRsshubBaseUrl] = useState("http://127.0.0.1:1200");
  const [startDocker, setStartDocker] = useState(true);
  const [savingRSSHub, setSavingRSSHub] = useState(false);
  const [rsshubResult, setRsshubResult] = useState<RSSHubConfigureResult | null>(null);
  const [showCookieGuide, setShowCookieGuide] = useState(true);
  const [showXApiSection, setShowXApiSection] = useState(false);
  const [xBearerToken, setXBearerToken] = useState("");
  const [showXBearer, setShowXBearer] = useState(false);
  const [savingXBearer, setSavingXBearer] = useState(false);

  // Finish / Copy state
  const [completing, setCompleting] = useState(false);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const hydrateFromResponses = useCallback(
    (appRes: AppSettingsResponse | null, envRes: DetectedEnvResponse | null) => {
      if (appRes) {
        setSettings(appRes);
        const reqProv = appRes.llm.requested_provider || appRes.llm.active_provider || "auto";
        const effectiveProv = reqProv === "heuristic" ? "auto" : reqProv;
        setInitialProvider(effectiveProv);

        // Never overwrite the user's in-progress AI tab/provider/input choices if loadAll resolves after interaction
        if (!userTouchedLLMRef.current) {
          setSelectedProvider(effectiveProv);
          const inferred = inferModeFromProvider(effectiveProv);
          // On first run with auto & at least one installed CLI, highlight that detected CLI right away
          if (isFirstRunRef.current && inferred === "auto" && envRes) {
            const firstInstalledCli = CLI_PROVIDERS.find((c) => envRes.clis?.[c.id]?.installed);
            if (firstInstalledCli) {
              setModeTab("cli");
              setSelectedProvider(firstInstalledCli.id);
            } else {
              setModeTab("auto");
            }
          } else {
            setModeTab(inferred);
          }

          setBaseUrlInput(appRes.llm.openai_base_url || "");
          setCliBinInput(appRes.llm.cli_bin || "");
          setTier1ModelInput(appRes.llm.tier1_model || "");
          setTier2ModelInput(appRes.llm.tier2_model || "");
          setDeepModelInput(appRes.llm.deep_model || "");
          setCompatModelInput(
            effectiveProv === "openai_compatible"
              ? appRes.llm.tier2_model || appRes.llm.tier1_model || ""
              : ""
          );
          setLlmDirty(false);
        }

        if (!userTouchedStorageRef.current) {
          setPetEnabled(appRes.pet_enabled);
          setStorageMode(appRes.storage?.mode || "local");
          setGdriveRemote(appRes.storage?.gdrive_rclone_remote || "");
        }
        if (!userTouchedXRef.current) {
          setXEnabled(appRes.x_enabled);
          setRsshubBaseUrl(appRes.x.rsshub_base_url || envRes?.rsshub_base_url || "http://127.0.0.1:1200");
        }
      }
      if (envRes) {
        setDetect(envRes);
        if (!userTouchedXRef.current) {
          setStartDocker(Boolean(envRes.docker_installed));
          if (!appRes?.x.rsshub_base_url && envRes.rsshub_base_url) {
            setRsshubBaseUrl(envRes.rsshub_base_url);
          }
        }
      }
      if (!userTouchedXRef.current) {
        const tokenAlreadyReady = Boolean(
          envRes?.rsshub_token_configured ?? appRes?.x.rsshub_token_configured
        );
        setShowCookieGuide(!tokenAlreadyReady);
      }
    },
    []
  );

  const loadAll = useCallback(
    async (epoch: number) => {
      setLoading(true);
      try {
        const [appRes, envRes] = await Promise.all([
          api.appSettings().catch(() => null),
          api.detectEnv().catch(() => null),
        ]);
        if (epoch !== openEpochRef.current || !wasOpenRef.current) return;
        hydrateFromResponses(appRes, envRes);
      } finally {
        if (epoch === openEpochRef.current) {
          setLoading(false);
        }
      }
    },
    [hydrateFromResponses]
  );

  const refreshDetect = async () => {
    if (detecting) return;
    setDetecting(true);
    try {
      const [appRes, envRes] = await Promise.all([
        api.appSettings().catch(() => null),
        api.detectEnv(),
      ]);
      if (appRes) setSettings(appRes);
      setDetect(envRes);
      setStartDocker(Boolean(envRes.docker_installed));
    } catch (err) {
      onNotifyRef.current(`环境检测失败: ${(err as Error).message}`, "err");
    } finally {
      setDetecting(false);
    }
  };

  const stopAuthPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    pollFailCountRef.current = 0;
  }, []);

  const cancelActiveAuthSession = useCallback(
    async (silent = true) => {
      stopAuthPolling();
      const cur = activeSessionRef.current;
      activeSessionRef.current = null;
      openedAuthUrlRef.current = "";
      setAuthSession(null);
      setAuthLoading(false);
      setPopupBlocked(false);
      setShowCallbackPaste(false);
      setAuthCodeInput("");
      if (
        cur &&
        cur.session_id &&
        cur.kind === "auth" &&
        ["starting", "awaiting_browser", "awaiting_code"].includes(cur.status)
      ) {
        try {
          await api.cancelCLIAuth(cur.session_id);
        } catch {
          // ignore already-finished session
        }
        if (!silent) {
          onNotifyRef.current("已取消登录验证");
        }
      }
    },
    [stopAuthPolling]
  );

  // Only initialize on open: false -> true and tear down on open: true -> false.
  // Parent re-renders (queue polling, health refresh, toasts) MUST NOT re-run this effect.
  useEffect(() => {
    if (open && !wasOpenRef.current) {
      wasOpenRef.current = true;
      const epoch = ++openEpochRef.current;
      userTouchedLLMRef.current = false;
      userTouchedStorageRef.current = false;
      userTouchedXRef.current = false;
      setStep(1);
      setTestResult(null);
      setStorageResult(null);
      setRsshubResult(null);
      setApiKeyInput("");
      setShowApiKey(false);
      setXAuthToken("");
      setShowXToken(false);
      setXBearerToken("");
      setShowXBearer(false);
      setShowAdvancedLLM(false);
      setShowXApiSection(false);
      setShowCallbackPaste(false);
      void cancelActiveAuthSession(true);
      void loadAll(epoch);
    } else if (!open && wasOpenRef.current) {
      wasOpenRef.current = false;
      openEpochRef.current += 1;
      void cancelActiveAuthSession(true);
    }
  }, [open, loadAll, cancelActiveAuthSession]);

  useEffect(() => {
    return () => {
      stopAuthPolling();
      const cur = activeSessionRef.current;
      if (
        cur &&
        cur.session_id &&
        cur.kind === "auth" &&
        ["starting", "awaiting_browser", "awaiting_code"].includes(cur.status)
      ) {
        void api.cancelCLIAuth(cur.session_id).catch(() => {});
      }
    };
  }, [stopAuthPolling]);

  if (!open) return null;

  const maybeAutoOpenAuthUrl = (url: string) => {
    if (!url || openedAuthUrlRef.current === url) return;
    openedAuthUrlRef.current = url;
    const opened = openExternalAuthUrl(url);
    setPopupBlocked(!opened);
  };

  const finalizeAuthenticatedProvider = async (providerId: string) => {
    try {
      const payload: { provider: string; cli_bin?: string } = { provider: providerId };
      const cleanBin = cliBinInput.trim();
      if (cleanBin && CLI_IDS.has(providerId)) {
        payload.cli_bin = cleanBin;
      }
      const saveRes = await api.saveLLMSettings(payload);
      const [freshApp, freshEnv] = await Promise.all([
        api.appSettings().catch(() => null),
        api.detectEnv().catch(() => null),
      ]);
      if (freshApp) {
        setSettings(freshApp);
        setInitialProvider(freshApp.llm.requested_provider || freshApp.llm.active_provider || providerId);
      }
      if (freshEnv) {
        setDetect(freshEnv);
      }
      setLlmDirty(false);
      onSettingsChangedRef.current();
      onNotifyRef.current(`验证成功，已启用 ${saveRes.llm.display_name}`);
    } catch (err) {
      await refreshDetect();
      onNotifyRef.current(`登录已完成，保存配置时提示：${(err as Error).message}`, "err");
    }
  };

  const markLLMDirty = () => {
    userTouchedLLMRef.current = true;
    setLlmDirty(true);
  };

  const startCLIAuthFlow = async (
    providerId: string,
    opts?: { forceReauth?: boolean; method?: "browser" | "device_auth" }
  ) => {
    if (!CLI_IDS.has(providerId)) return;
    userTouchedLLMRef.current = true;
    await cancelActiveAuthSession(true);
    setAuthLoading(true);
    setTestResult(null);
    setPopupBlocked(false);
    setShowCallbackPaste(false);
    setAuthCodeInput("");
    try {
      const remoteWeb = isRemoteBrowserClient();
      const effectiveMethod = opts?.method || "browser";
      const res = await api.startCLIAuth({
        provider: providerId,
        cli_bin: cliBinInput.trim() || undefined,
        force_reauth: Boolean(opts?.forceReauth),
        method: effectiveMethod,
      });
      activeSessionRef.current = res;
      setAuthSession(res);
      if (remoteWeb && res.callback_url) {
        setShowCallbackPaste(true);
      }
      if (res.auth_url) {
        maybeAutoOpenAuthUrl(res.auth_url);
      }
      if (res.status === "succeeded") {
        await finalizeAuthenticatedProvider(providerId);
        return;
      }
      if (res.status === "failed" || res.status === "cancelled" || !res.session_id) {
        return;
      }

      // Poll until the browser OAuth flow completes (tolerating transient network/focus hiccups)
      const sid = res.session_id;
      pollFailCountRef.current = 0;
      pollTimerRef.current = window.setInterval(async () => {
        try {
          const next = await api.getCLIAuthStatus(sid);
          pollFailCountRef.current = 0;
          if (activeSessionRef.current?.session_id !== sid) return;
          activeSessionRef.current = next;
          setAuthSession(next);
          if (remoteWeb && next.callback_url) {
            setShowCallbackPaste(true);
          }
          if (next.auth_url) {
            maybeAutoOpenAuthUrl(next.auth_url);
          }
          if (next.status === "succeeded") {
            stopAuthPolling();
            await finalizeAuthenticatedProvider(providerId);
          } else if (next.status === "failed" || next.status === "cancelled") {
            stopAuthPolling();
          }
        } catch (err) {
          pollFailCountRef.current += 1;
          const msg = (err as Error)?.message || "";
          if (msg.includes("404") || msg.includes("不存在") || pollFailCountRef.current >= 5) {
            stopAuthPolling();
          }
        }
      }, 1200);
    } catch (err) {
      const msg = (err as Error).message;
      setAuthSession({
        session_id: "",
        provider: providerId,
        kind: "auth",
        status: "failed",
        auth_url: "",
        callback_url: "",
        device_code: "",
        needs_code_input: false,
        message: "",
        error: msg,
        output_tail: "",
        logged_in: false,
        auth_detail: "",
        cli_path: "",
      });
      onNotifyRef.current(`拉起验证界面失败: ${msg}`, "err");
    } finally {
      setAuthLoading(false);
    }
  };

  const handleSubmitAuthCode = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!authSession?.session_id || !authCodeInput.trim() || submittingAuthCode) return;
    setSubmittingAuthCode(true);
    try {
      const updated = await api.submitCLIAuthInput(authSession.session_id, authCodeInput.trim());
      activeSessionRef.current = updated;
      setAuthSession(updated);
      setAuthCodeInput("");
    } catch (err) {
      onNotifyRef.current(`提交验证信息失败: ${(err as Error).message}`, "err");
    } finally {
      setSubmittingAuthCode(false);
    }
  };

  const startCLIInstallFlow = async (providerId: string) => {
    if (!CLI_IDS.has(providerId)) return;
    userTouchedLLMRef.current = true;
    await cancelActiveAuthSession(true);
    setAuthLoading(true);
    setTestResult(null);
    try {
      const res = await api.startCLIInstall(providerId);
      activeSessionRef.current = res;
      setAuthSession(res);
      if (res.status === "succeeded") {
        await refreshDetect();
        await startCLIAuthFlow(providerId, { forceReauth: false });
        return;
      }
      if (res.status === "failed" || !res.session_id) return;

      const sid = res.session_id;
      pollTimerRef.current = window.setInterval(async () => {
        try {
          const next = await api.getCLIInstallStatus(sid);
          if (activeSessionRef.current?.session_id !== sid) return;
          activeSessionRef.current = next;
          setAuthSession(next);
          if (next.status === "succeeded") {
            stopAuthPolling();
            await refreshDetect();
            onNotify("CLI 安装完成，正在自动拉起登录验证...");
            await startCLIAuthFlow(providerId, { forceReauth: false });
          } else if (next.status === "failed" || next.status === "cancelled") {
            stopAuthPolling();
          }
        } catch {
          stopAuthPolling();
        }
      }, 1500);
    } catch (err) {
      const msg = (err as Error).message;
      setAuthSession({
        session_id: "",
        provider: providerId,
        kind: "install",
        status: "failed",
        auth_url: "",
        device_code: "",
        needs_code_input: false,
        message: "",
        error: msg,
        output_tail: "",
        logged_in: false,
        auth_detail: "",
        cli_path: "",
      });
      onNotify(`自动安装失败: ${msg}`, "err");
    } finally {
      setAuthLoading(false);
    }
  };

  const handleCopy = async (key: string, value: string) => {
    const ok = await copyTextSafe(value);
    if (ok) {
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey((cur) => (cur === key ? null : cur)), 1800);
    } else {
      onNotify("复制失败，请手动选中命令复制", "err");
    }
  };

  const selectProviderCard = (nextProvider: string, opts?: { autoTriggerAuth?: boolean }) => {
    userTouchedLLMRef.current = true;
    const switching = nextProvider !== selectedProvider;
    setSelectedProvider(nextProvider);
    setTestResult(null);
    markLLMDirty();

    if (switching && activeSessionRef.current && activeSessionRef.current.provider !== nextProvider) {
      void cancelActiveAuthSession(true);
    }

    if (nextProvider !== initialProvider) {
      // Avoid carrying model names, custom CLI path, or API keys across incompatible providers
      setApiKeyInput("");
      setCliBinInput("");
      setTier1ModelInput("");
      setTier2ModelInput("");
      setDeepModelInput("");
      if (nextProvider !== "openai_compatible") {
        setCompatModelInput("");
      }
    } else if (settings) {
      setCliBinInput(settings.llm.cli_bin || "");
      setTier1ModelInput(settings.llm.tier1_model || "");
      setTier2ModelInput(settings.llm.tier2_model || "");
      setDeepModelInput(settings.llm.deep_model || "");
      setCompatModelInput(
        nextProvider === "openai_compatible"
          ? settings.llm.tier2_model || settings.llm.tier1_model || ""
          : ""
      );
    }

    // Automatically launch verification UI when user selects an installed-but-unauthenticated CLI,
    // without killing/restarting an OAuth session that is already running for this same CLI.
    if (opts?.autoTriggerAuth && CLI_IDS.has(nextProvider)) {
      const cur = activeSessionRef.current;
      const alreadyRunningForSameProvider = Boolean(
        cur &&
          cur.provider === nextProvider &&
          cur.kind === "auth" &&
          ["starting", "awaiting_browser", "awaiting_code"].includes(cur.status)
      );
      if (alreadyRunningForSameProvider) {
        return;
      }
      const cliInfo = detect?.clis?.[nextProvider];
      if (cliInfo?.installed && cliInfo.logged_in !== true) {
        void startCLIAuthFlow(nextProvider, { forceReauth: false });
      }
    }
  };

  const handleSwitchModeTab = (nextMode: LLMModeTab) => {
    userTouchedLLMRef.current = true;
    setModeTab(nextMode);
    if (nextMode === "auto") {
      selectProviderCard("auto");
    } else if (nextMode === "cli") {
      if (!CLI_IDS.has(selectedProvider)) {
        const firstLoggedIn = CLI_PROVIDERS.find(
          (c) => detect?.clis?.[c.id]?.installed && detect?.clis?.[c.id]?.logged_in === true
        );
        const firstInstalled = CLI_PROVIDERS.find((c) => detect?.clis?.[c.id]?.installed);
        selectProviderCard(firstLoggedIn?.id || firstInstalled?.id || "claude_code");
      }
    } else if (nextMode === "api") {
      if (!API_IDS.has(selectedProvider)) {
        selectProviderCard("openai_api");
      }
    }
  };

  const buildLLMPayload = () => {
    const payload: {
      provider: string;
      api_key?: string;
      base_url?: string;
      cli_bin?: string;
      tier1_model?: string;
      tier2_model?: string;
      deep_model?: string;
    } = { provider: selectedProvider };

    if (apiKeyInput.trim()) payload.api_key = apiKeyInput.trim();
    if (selectedProvider === "openai_compatible" && baseUrlInput.trim()) {
      payload.base_url = baseUrlInput.trim();
    }
    if ((CLI_IDS.has(selectedProvider) || selectedProvider === "auto") && cliBinInput.trim()) {
      payload.cli_bin = cliBinInput.trim();
    }

    if (selectedProvider === "openai_compatible") {
      const t1 = tier1ModelInput.trim() || compatModelInput.trim();
      const t2 = tier2ModelInput.trim() || compatModelInput.trim();
      if (t1) payload.tier1_model = t1;
      if (t2) payload.tier2_model = t2;
      if (deepModelInput.trim()) payload.deep_model = deepModelInput.trim();
    } else {
      if (tier1ModelInput.trim()) payload.tier1_model = tier1ModelInput.trim();
      if (tier2ModelInput.trim()) payload.tier2_model = tier2ModelInput.trim();
      if (deepModelInput.trim()) payload.deep_model = deepModelInput.trim();
    }
    return payload;
  };

  const handleSaveLLM = async (silent = false): Promise<boolean> => {
    if (savingLLM) return false;
    setSavingLLM(true);
    try {
      const res = await api.saveLLMSettings(buildLLMPayload());
      const fresh = await api.appSettings().catch(() => null);
      if (fresh) {
        setSettings(fresh);
        setInitialProvider(fresh.llm.requested_provider || fresh.llm.active_provider || selectedProvider);
      }
      setApiKeyInput("");
      setLlmDirty(false);
      onSettingsChanged();
      if (CLI_IDS.has(selectedProvider) && res.auth?.logged_in === false) {
        if (!silent) {
          onNotify(`已选择 ${res.llm.display_name}，正在自动拉起登录验证...`);
        }
        void startCLIAuthFlow(selectedProvider, { forceReauth: false });
        return true;
      }
      if (!silent) {
        onNotify(`已保存模型配置：${res.llm.display_name}`);
      }
      return true;
    } catch (err) {
      onNotify(`保存模型配置失败: ${(err as Error).message}`, "err");
      return false;
    } finally {
      setSavingLLM(false);
    }
  };

  const handleTestLLM = async () => {
    if (testingLLM) return;
    setTestingLLM(true);
    setTestResult(null);
    try {
      const res = await api.testLLMConnection(buildLLMPayload());
      setTestResult(res);
    } catch (err) {
      setTestResult({
        ok: false,
        provider: selectedProvider,
        display_name: selectedProvider,
        latency_ms: 0,
        reply: "",
        error: (err as Error).message,
      });
    } finally {
      setTestingLLM(false);
    }
  };

  const handleTogglePet = async () => {
    if (savingPet) return;
    userTouchedStorageRef.current = true;
    const next = !petEnabled;
    setPetEnabled(next);
    onSettingsChanged({ pet_enabled: next });
    setSavingPet(true);
    try {
      const res = await api.savePreferences({ pet_enabled: next });
      onSettingsChanged(res.app_settings);
    } catch (err) {
      onNotify(`保存小宠物偏好失败: ${(err as Error).message}`, "err");
    } finally {
      setSavingPet(false);
    }
  };

  const handleSelectStorageMode = async (nextMode: StorageMode) => {
    userTouchedStorageRef.current = true;
    setStorageMode(nextMode);
    setStorageResult(null);
    if (nextMode === "local") {
      setSavingStorage(true);
      try {
        const res = await api.saveStorageSettings({ mode: "local" });
        const fresh = await api.appSettings().catch(() => null);
        if (fresh) setSettings(fresh);
        onSettingsChanged(res.app_settings);
        setStorageResult({ ok: true, message: "已切换为仅存放在本地（./data）" });
      } catch (err) {
        const msg = (err as Error).message;
        setStorageResult({ ok: false, message: msg });
        onNotify(`保存存储设置失败: ${msg}`, "err");
      } finally {
        setSavingStorage(false);
      }
    }
  };

  const handleSaveGdriveStorage = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingStorage) return;
    setSavingStorage(true);
    setStorageResult(null);
    try {
      const res = await api.saveStorageSettings({
        mode: "local_with_gdrive",
        gdrive_rclone_remote: gdriveRemote.trim(),
      });
      const fresh = await api.appSettings().catch(() => null);
      if (fresh) setSettings(fresh);
      onSettingsChanged(res.app_settings);
      setStorageResult({
        ok: true,
        message: `已启用 Google Drive 备份（${res.storage.gdrive_rclone_remote}）`,
      });
      onNotify("已保存 Google Drive 备份配置");
    } catch (err) {
      const msg = (err as Error).message;
      setStorageResult({ ok: false, message: msg });
      onNotify(`保存失败: ${msg}`, "err");
    } finally {
      setSavingStorage(false);
    }
  };

  const handleRunGdriveSync = async (dryRun: boolean) => {
    if (syncingDrive) return;
    setSyncingDrive(true);
    setStorageResult(null);
    try {
      const res = await api.syncGdrive(dryRun);
      if (res.ok) {
        setStorageResult({
          ok: true,
          message: dryRun
            ? `rclone 预检通过（${res.remote || gdriveRemote}）`
            : `已将本地数据库快照与归档同步至 ${res.remote || gdriveRemote}`,
        });
      } else {
        setStorageResult({
          ok: false,
          message: res.reason || res.stderr || "同步失败，请检查 rclone 配置",
        });
      }
    } catch (err) {
      setStorageResult({ ok: false, message: (err as Error).message });
    } finally {
      setSyncingDrive(false);
    }
  };

  const handleToggleX = async () => {
    if (savingXToggle) return;
    userTouchedXRef.current = true;
    const next = !xEnabled;
    setXEnabled(next);
    onSettingsChanged({ x_enabled: next });
    setSavingXToggle(true);
    try {
      const res = await api.savePreferences({ x_enabled: next });
      onSettingsChanged(res.app_settings);
    } catch (err) {
      onNotify(`保存 X 追踪设置失败: ${(err as Error).message}`, "err");
    } finally {
      setSavingXToggle(false);
    }
  };

  const handleConfigureRSSHub = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingRSSHub) return;
    setSavingRSSHub(true);
    setRsshubResult(null);
    try {
      const res = await api.configureRSSHub({
        auth_token: xAuthToken.trim() || undefined,
        proxy_uri: proxyUri.trim() || undefined,
        rsshub_base_url: rsshubBaseUrl.trim() || undefined,
        start_docker: startDocker,
        x_enabled: true,
      });
      setRsshubResult(res);
      setXEnabled(res.x_enabled);
      if (xAuthToken.trim()) setXAuthToken("");
      await refreshDetect();
      onSettingsChanged({
        x_enabled: res.x_enabled,
        rsshub_configured: res.rsshub_token_configured || res.rsshub_reachable,
      });
      onNotify(res.message || "RSSHub 配置已更新", res.ok ? "ok" : "err");
    } catch (err) {
      const msg = (err as Error).message;
      setRsshubResult({
        ok: false,
        rsshub_reachable: Boolean(detect?.rsshub_reachable),
        rsshub_token_configured: Boolean(detect?.rsshub_token_configured),
        x_enabled: xEnabled,
        message: msg,
      });
      onNotify(`RSSHub 配置失败: ${msg}`, "err");
    } finally {
      setSavingRSSHub(false);
    }
  };

  const handleSaveXBearer = async () => {
    if (!xBearerToken.trim() || savingXBearer) return;
    setSavingXBearer(true);
    try {
      const res = await api.configureRSSHub({
        x_bearer_token: xBearerToken.trim(),
        x_enabled: true,
      });
      setXBearerToken("");
      setRsshubResult(res);
      await refreshDetect();
      onSettingsChanged({ x_enabled: true, x_api_configured: true });
      onNotify(res.message || "已保存 X API v2 Bearer Token");
    } catch (err) {
      onNotify(`保存 Bearer Token 失败: ${(err as Error).message}`, "err");
    } finally {
      setSavingXBearer(false);
    }
  };

  const handleNextStep = async () => {
    if (step === 1 && llmDirty) {
      const saved = await handleSaveLLM(true);
      if (!saved) return;
    }
    setStep((s) => (s < 3 ? ((s + 1) as WizardStep) : s));
  };

  const handleFinish = async () => {
    if (completing) return;
    setCompleting(true);
    try {
      if (llmDirty) {
        const saved = await handleSaveLLM(true);
        if (!saved) {
          setCompleting(false);
          return;
        }
      }
      const res = await api.completeOnboarding({
        pet_enabled: petEnabled,
        x_enabled: xEnabled,
      });
      onSettingsChanged(res.app_settings);
      onNotify(isFirstRun ? "初始化完成，欢迎使用 PaperFlow" : "偏好设置已保存");
      onClose();
    } catch (err) {
      onNotify(`保存设置失败: ${(err as Error).message}`, "err");
    } finally {
      setCompleting(false);
    }
  };

  const activeApiMeta = API_PROVIDERS.find((p) => p.id === selectedProvider) || API_PROVIDERS[0];
  const activeCliMeta = CLI_PROVIDERS.find((p) => p.id === selectedProvider);

  const hasSavedKeyFor = (kind: "openai" | "anthropic" | "gemini"): boolean => {
    if (!settings) return false;
    if (kind === "openai") return settings.llm.has_openai_key;
    if (kind === "anthropic") return settings.llm.has_anthropic_key;
    return settings.llm.has_gemini_key;
  };

  const maskedKeyFor = (kind: "openai" | "anthropic" | "gemini"): string => {
    if (!settings?.llm.masked_keys) return "";
    return settings.llm.masked_keys[kind] || "";
  };

  const llmConfigured = Boolean(settings?.llm.configured);
  const rsshubTokenReady = Boolean(
    detect?.rsshub_token_configured ?? settings?.x.rsshub_token_configured
  );
  const rsshubOnline = Boolean(detect?.rsshub_reachable);
  const dockerReady = Boolean(detect?.docker_installed);

  const selectedCliTestTip =
    activeCliMeta?.installHint ||
    (selectedProvider === "auto"
      ? "请在终端登录任一 CLI，或切换到 API Key 模式"
      : "请检查 API Key、模型名称与网络后重试");

  const hasActiveAuthTask = Boolean(
    authLoading ||
      (authSession &&
        ["starting", "awaiting_browser", "awaiting_code", "installing"].includes(authSession.status))
  );

  return (
    <div
      className="pf-modal-backdrop"
      onClick={() => {
        if (!hasActiveAuthTask) onClose();
      }}
      role="dialog"
      aria-modal="true"
      aria-labelledby="pf-onboard-title"
    >
      <div className="pf-modal pf-onboard-modal" onClick={(e) => e.stopPropagation()}>
        {/* Header */}
        <div className="pf-modal-head pf-onboard-head">
          <div className="pf-modal-title-group">
            <span className="pf-focus-head-icon" aria-hidden="true">
              {isFirstRun ? <Sparkles size={16} strokeWidth={2} /> : <Settings size={16} strokeWidth={2} />}
            </span>
            <h3 id="pf-onboard-title">
              {isFirstRun ? "欢迎使用 PaperFlow" : "偏好设置"}
            </h3>
          </div>
          <button
            type="button"
            className="pf-icon-btn"
            onClick={onClose}
            aria-label="关闭设置窗口"
            title="稍后配置 (Esc)"
          >
            <X size={16} />
          </button>
        </div>

        {/* Clickable 3-Step Progress Pills */}
        <div className="pf-onboard-stepper" role="tablist" aria-label="配置步骤">
          {(
            [
              { id: 1 as const, label: "1. AI 模型", done: llmConfigured },
              { id: 2 as const, label: "2. 存储与桌面", done: step > 2 || !isFirstRun },
              {
                id: 3 as const,
                label: "3. X 与 RSSHub",
                done: !xEnabled || rsshubTokenReady || Boolean(settings?.x.has_x_bearer_token),
              },
            ] as const
          ).map((s) => {
            const active = step === s.id;
            return (
              <button
                key={s.id}
                type="button"
                role="tab"
                aria-selected={active}
                className={`pf-onboard-step-pill ${active ? "active" : ""} ${s.done ? "done" : ""}`}
                onClick={() => setStep(s.id)}
              >
                <span className="pf-onboard-step-dot" aria-hidden="true">
                  {s.done && !active ? <Check size={10} strokeWidth={3} /> : s.id}
                </span>
                <span>{s.label}</span>
              </button>
            );
          })}
        </div>

        {/* Scrollable Step Body */}
        <div className="pf-onboard-body">
          {loading && !settings ? (
            <div className="pf-onboard-loading" aria-busy="true">
              <Loader2 size={20} className="spin" />
              <span>正在检测本机 AI CLI 与服务环境...</span>
            </div>
          ) : (
            <>
              {/* ================= STEP 1: AI MODEL CONNECTION ================= */}
              {step === 1 && (
                <div className="pf-onboard-section">
                  <div className="pf-onboard-status-bar">
                    <div className="pf-onboard-status-left">
                      <span
                        className={`pf-onboard-live-dot ${llmConfigured ? "ok" : "warn"}`}
                        aria-hidden="true"
                      />
                      <span className="pf-onboard-status-text">
                        {llmConfigured && settings ? (
                          <>
                            当前：<strong>{settings.llm.display_name}</strong>
                          </>
                        ) : (
                          <>未连接 AI 模型</>
                        )}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="pf-focus-inline-btn"
                      onClick={() => void refreshDetect()}
                      disabled={detecting}
                    >
                      <RefreshCw size={11} className={detecting ? "spin" : ""} />
                      <span>刷新</span>
                    </button>
                  </div>

                  {/* Mode Switcher */}
                  <div className="pf-onboard-mode-row">
                    <div className="pf-segmented full" role="tablist" aria-label="AI 接入方式">
                      <button
                        type="button"
                        role="tab"
                        aria-selected={modeTab === "cli"}
                        className={modeTab === "cli" ? "active" : ""}
                        onClick={() => handleSwitchModeTab("cli")}
                      >
                        <Terminal size={12} />
                        <span>CLI 账号</span>
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={modeTab === "api"}
                        className={modeTab === "api" ? "active" : ""}
                        onClick={() => handleSwitchModeTab("api")}
                      >
                        <KeyRound size={12} />
                        <span>API Key</span>
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={modeTab === "auto"}
                        className={modeTab === "auto" ? "active" : ""}
                        onClick={() => handleSwitchModeTab("auto")}
                      >
                        <Zap size={12} />
                        <span>自动</span>
                      </button>
                    </div>
                  </div>

                  {/* CLI 2x2 Grid + Automatic Verification / Install Panel */}
                  {modeTab === "cli" && (
                    <>
                      <div className="pf-onboard-grid">
                        {CLI_PROVIDERS.map((cli) => {
                          const info = detect?.clis?.[cli.id];
                          const installed = Boolean(info?.installed);
                          const loggedIn = info?.logged_in === true;
                          const selected = selectedProvider === cli.id;
                          const stateClass = loggedIn ? "ok" : installed ? "warn" : "";
                          const dotClass = loggedIn ? "ok" : installed ? "warn" : "muted";
                          const stateLabel = loggedIn ? "已登录" : installed ? "待登录" : "未安装";
                          const subCopy = loggedIn
                            ? info?.auth_detail || "本机已授权，可直接使用"
                            : installed
                              ? "点击自动拉起验证登录"
                              : info?.can_auto_install
                                ? "点击下方一键安装并登录"
                                : "未检测到本机安装";
                          return (
                            <div
                              key={cli.id}
                              role="button"
                              tabIndex={0}
                              className={`pf-onboard-card ${selected ? "selected" : ""}`}
                              onClick={() => selectProviderCard(cli.id, { autoTriggerAuth: true })}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                  e.preventDefault();
                                  selectProviderCard(cli.id, { autoTriggerAuth: true });
                                }
                              }}
                            >
                              <div className="pf-onboard-card-top">
                                <div className="pf-onboard-card-title">
                                  <Terminal size={14} />
                                  <strong>{cli.name}</strong>
                                </div>
                                <span className={`pf-onboard-card-state ${stateClass}`}>
                                  <span className={`pf-onboard-live-dot ${dotClass}`} aria-hidden="true" />
                                  <span>{stateLabel}</span>
                                </span>
                              </div>
                              <p className="pf-onboard-card-desc pf-onboard-cli-sub">{subCopy}</p>
                            </div>
                          );
                        })}
                      </div>

                      {/* Contextual CLI Auth / Install Panel */}
                      {activeCliMeta && (() => {
                        const cliInfo = detect?.clis?.[activeCliMeta.id];
                        const installed = Boolean(cliInfo?.installed);
                        const loggedIn = cliInfo?.logged_in === true;
                        const hasMatchingSession =
                          authSession && authSession.provider === activeCliMeta.id;
                        const isAuthRunning = Boolean(
                          hasMatchingSession &&
                            authSession.kind === "auth" &&
                            ["starting", "awaiting_browser", "awaiting_code"].includes(authSession.status)
                        );
                        const isInstalling = Boolean(
                          hasMatchingSession &&
                            authSession.kind === "install" &&
                            authSession.status === "installing"
                        );
                        const isActiveProvider =
                          settings?.llm.active_provider === activeCliMeta.id &&
                          settings?.llm.requested_provider === activeCliMeta.id;
                        const installCopyId = `install:${activeCliMeta.id}`;

                        return (
                          <div className="pf-onboard-config-panel pf-onboard-auth-panel">
                            {/* Case 1: Active OAuth verification or auto-install session */}
                            {(authLoading || hasMatchingSession) ? (
                              <div className="pf-onboard-auth-live">
                                <div className="pf-onboard-auth-head">
                                  <div className="pf-onboard-auth-title">
                                    {authLoading || isAuthRunning || isInstalling ? (
                                      <Loader2 size={15} className="spin pf-onboard-accent-icon" />
                                    ) : authSession?.status === "succeeded" ? (
                                      <CheckCircle2 size={15} className="pf-onboard-ok-icon" />
                                    ) : (
                                      <AlertCircle size={15} className="pf-onboard-err-icon" />
                                    )}
                                    <strong>
                                      {authLoading
                                        ? `正在启动 ${activeCliMeta.name} 验证...`
                                        : isInstalling
                                          ? `正在自动安装 ${activeCliMeta.name}...`
                                          : authSession?.status === "succeeded"
                                            ? `${activeCliMeta.name} 已验证并就绪`
                                            : authSession?.status === "failed"
                                              ? `${activeCliMeta.name} 验证未完成`
                                              : authSession?.status === "cancelled"
                                                ? "已取消验证"
                                                : `正在等待 ${activeCliMeta.name} 授权...`}
                                    </strong>
                                  </div>
                                  {(isAuthRunning || isInstalling) && (
                                    <button
                                      type="button"
                                      className="pf-focus-inline-btn"
                                      onClick={() => void cancelActiveAuthSession(false)}
                                    >
                                      取消
                                    </button>
                                  )}
                                </div>

                                {(authSession?.message || authSession?.error) && (
                                  <p
                                    className={`pf-onboard-auth-msg ${
                                      authSession.status === "failed" ? "err" : ""
                                    }`}
                                  >
                                    {authSession.status === "failed"
                                      ? authSession.error || authSession.message
                                      : authSession.message}
                                  </p>
                                )}

                                {popupBlocked && authSession?.auth_url && isAuthRunning && (
                                  <p className="pf-onboard-auth-warn">
                                    浏览器拦截了自动弹窗，请点击下方按钮打开验证页面完成登录。
                                  </p>
                                )}

                                {/* Device code pill when using --device-auth */}
                                {authSession?.device_code && isAuthRunning && (
                                  <div className="pf-onboard-device-code-row">
                                    <span className="pf-onboard-device-label">一次性验证码</span>
                                    <code className="pf-onboard-device-code">
                                      {authSession.device_code}
                                    </code>
                                    <button
                                      type="button"
                                      className="pf-onboard-copy-btn"
                                      onClick={() =>
                                        void handleCopy("device_code", authSession.device_code)
                                      }
                                    >
                                      {copiedKey === "device_code" ? (
                                        <Check size={11} />
                                      ) : (
                                        <Copy size={11} />
                                      )}
                                      <span>{copiedKey === "device_code" ? "已复制" : "复制"}</span>
                                    </button>
                                  </div>
                                )}

                                {/* Primary verification actions */}
                                {isAuthRunning && (
                                  <div className="pf-onboard-auth-actions">
                                    {authSession?.auth_url && (
                                      <button
                                        type="button"
                                        className="pf-pill-btn ai"
                                        onClick={() => {
                                          const ok = openExternalAuthUrl(authSession.auth_url);
                                          setPopupBlocked(!ok);
                                        }}
                                      >
                                        <ExternalLink size={13} />
                                        <span>打开验证页面</span>
                                      </button>
                                    )}
                                    {activeCliMeta.supportsDeviceAuth && !authSession?.device_code && (
                                      <button
                                        type="button"
                                        className="pf-pill-btn"
                                        onClick={() =>
                                          void startCLIAuthFlow(activeCliMeta.id, {
                                            forceReauth: true,
                                            method: "device_auth",
                                          })
                                        }
                                      >
                                        <span>改用设备码登录</span>
                                      </button>
                                    )}
                                    {authSession?.callback_url && !authSession?.needs_code_input && (
                                      <button
                                        type="button"
                                        className="pf-focus-inline-btn"
                                        onClick={() => setShowCallbackPaste((v) => !v)}
                                      >
                                        <span>{showCallbackPaste ? "收起回调粘贴" : "无法自动回调？粘贴链接"}</span>
                                      </button>
                                    )}
                                  </div>
                                )}

                                {/* Inline code / local callback URL submission */}
                                {(authSession?.needs_code_input || (showCallbackPaste && authSession?.callback_url)) &&
                                  isAuthRunning && (
                                    <form
                                      className="pf-onboard-code-form"
                                      onSubmit={(e) => void handleSubmitAuthCode(e)}
                                    >
                                      <input
                                        type="text"
                                        placeholder={
                                          authSession.needs_code_input
                                            ? "如果浏览器返回了授权码，请粘贴到这里..."
                                            : `粘贴浏览器跳转后的回调地址（${authSession.callback_url}?code=...）`
                                        }
                                        value={authCodeInput}
                                        onChange={(e) => setAuthCodeInput(e.target.value)}
                                      />
                                      <button
                                        type="submit"
                                        className="pf-pill-btn ai"
                                        disabled={!authCodeInput.trim() || submittingAuthCode}
                                      >
                                        {submittingAuthCode ? (
                                          <Loader2 size={12} className="spin" />
                                        ) : (
                                          <Send size={12} />
                                        )}
                                        <span>{authSession.needs_code_input ? "提交授权码" : "提交回调链接"}</span>
                                      </button>
                                    </form>
                                  )}

                                {/* Retry / re-auth buttons on failure or completion */}
                                {authSession?.status === "failed" && (
                                  <div className="pf-onboard-auth-actions">
                                    {installed ? (
                                      <>
                                        <button
                                          type="button"
                                          className="pf-pill-btn ai"
                                          onClick={() =>
                                            void startCLIAuthFlow(activeCliMeta.id, {
                                              forceReauth: true,
                                            })
                                          }
                                        >
                                          <LogIn size={13} />
                                          <span>重新拉起验证</span>
                                        </button>
                                        {activeCliMeta.supportsDeviceAuth && (
                                          <button
                                            type="button"
                                            className="pf-pill-btn"
                                            onClick={() =>
                                              void startCLIAuthFlow(activeCliMeta.id, {
                                                forceReauth: true,
                                                method: "device_auth",
                                              })
                                            }
                                          >
                                            <span>改用设备码登录</span>
                                          </button>
                                        )}
                                      </>
                                    ) : cliInfo?.can_auto_install ? (
                                      <button
                                        type="button"
                                        className="pf-pill-btn ai"
                                        onClick={() => void startCLIInstallFlow(activeCliMeta.id)}
                                      >
                                        <Download size={13} />
                                        <span>重试安装</span>
                                      </button>
                                    ) : null}
                                  </div>
                                )}

                                {authSession?.output_tail &&
                                  (isInstalling || authSession.status === "failed") && (
                                    <pre className="pf-onboard-docker-log">
                                      {authSession.output_tail.slice(-600)}
                                    </pre>
                                  )}
                              </div>
                            ) : installed ? (
                              /* Case 2: Installed CLI resting panel (logged in vs needs login) */
                              <div className="pf-onboard-auth-ready">
                                <div className="pf-onboard-auth-head">
                                  <div className="pf-onboard-auth-title">
                                    {loggedIn ? (
                                      <CheckCircle2 size={15} className="pf-onboard-ok-icon" />
                                    ) : (
                                      <LogIn size={15} className="pf-onboard-accent-icon" />
                                    )}
                                    <strong>
                                      {loggedIn
                                        ? `${activeCliMeta.name} 已登录`
                                        : `${activeCliMeta.name} 待授权登录`}
                                    </strong>
                                    {loggedIn && isActiveProvider && (
                                      <span className="pf-onboard-badge green">使用中</span>
                                    )}
                                  </div>
                                  <div className="pf-onboard-auth-actions">
                                    {loggedIn ? (
                                      <button
                                        type="button"
                                        className="pf-focus-inline-btn"
                                        onClick={() =>
                                          void startCLIAuthFlow(activeCliMeta.id, {
                                            forceReauth: true,
                                          })
                                        }
                                      >
                                        <LogIn size={11} />
                                        <span>切换账号 / 重新验证</span>
                                      </button>
                                    ) : (
                                      <button
                                        type="button"
                                        className="pf-pill-btn ai"
                                        onClick={() =>
                                          void startCLIAuthFlow(activeCliMeta.id, {
                                            forceReauth: false,
                                          })
                                        }
                                      >
                                        <LogIn size={13} />
                                        <span>自动拉起验证界面</span>
                                      </button>
                                    )}
                                  </div>
                                </div>
                                <div className="pf-onboard-auth-meta">
                                  <span>{cliInfo?.auth_detail || activeCliMeta.installHint}</span>
                                  {(cliInfo?.display_path || cliInfo?.path) && (
                                    <code
                                      className="pf-onboard-card-path"
                                      title={cliInfo.display_path || cliInfo.path}
                                    >
                                      {cliInfo.display_path || cliInfo.path}
                                    </code>
                                  )}
                                </div>
                              </div>
                            ) : (
                              /* Case 3: Not installed -> One-click install & auto-login */
                              <div className="pf-onboard-auth-install">
                                <div className="pf-onboard-auth-head">
                                  <div className="pf-onboard-auth-title">
                                    <Download size={15} className="pf-onboard-accent-icon" />
                                    <strong>本机尚未安装 {activeCliMeta.name}</strong>
                                  </div>
                                </div>
                                <p className="pf-onboard-auth-msg">
                                  已自动检索系统 PATH、~/.local/bin 及 nvm / fnm / volta / npm 目录，未找到{" "}
                                  <code>{activeCliMeta.id === "claude_code" ? "claude" : activeCliMeta.id === "codex_cli" ? "codex" : activeCliMeta.id === "gemini_cli" ? "gemini" : "agy"}</code>。
                                </p>
                                <div className="pf-onboard-auth-actions">
                                  {cliInfo?.can_auto_install && (
                                    <button
                                      type="button"
                                      className="pf-pill-btn ai"
                                      onClick={() => void startCLIInstallFlow(activeCliMeta.id)}
                                    >
                                      <Download size={13} />
                                      <span>一键安装并拉起登录</span>
                                    </button>
                                  )}
                                  <button
                                    type="button"
                                    className="pf-pill-btn"
                                    onClick={() => setShowAdvancedLLM(true)}
                                  >
                                    <span>手动指定路径</span>
                                  </button>
                                </div>
                                {cliInfo?.install_cmd && (
                                  <div className="pf-onboard-cmd-row">
                                    <code className="pf-onboard-cmd">{cliInfo.install_cmd}</code>
                                    <button
                                      type="button"
                                      className="pf-onboard-copy-btn"
                                      onClick={() =>
                                        void handleCopy(installCopyId, cliInfo.install_cmd || "")
                                      }
                                    >
                                      {copiedKey === installCopyId ? (
                                        <Check size={11} />
                                      ) : (
                                        <Copy size={11} />
                                      )}
                                      <span>{copiedKey === installCopyId ? "已复制" : "复制"}</span>
                                    </button>
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })()}
                    </>
                  )}

                  {/* API 2x2 Grid + Detail Config Card */}
                  {modeTab === "api" && (
                    <>
                      <div className="pf-onboard-grid">
                        {API_PROVIDERS.map((prov) => {
                          const selected = selectedProvider === prov.id;
                          const hasKey =
                            prov.id === "openai_compatible"
                              ? Boolean(settings?.llm.openai_base_url)
                              : hasSavedKeyFor(prov.keyKind);
                          return (
                            <div
                              key={prov.id}
                              role="button"
                              tabIndex={0}
                              className={`pf-onboard-card ${selected ? "selected" : ""}`}
                              onClick={() => selectProviderCard(prov.id)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                  e.preventDefault();
                                  selectProviderCard(prov.id);
                                }
                              }}
                            >
                              <div className="pf-onboard-card-top">
                                <div className="pf-onboard-card-title">
                                  {prov.id === "openai_compatible" ? (
                                    <Server size={14} />
                                  ) : (
                                    <KeyRound size={14} />
                                  )}
                                  <strong>{prov.name}</strong>
                                </div>
                                {hasKey && (
                                  <span className="pf-onboard-card-state ok">
                                    <span className="pf-onboard-live-dot ok" aria-hidden="true" />
                                    <span>已配置</span>
                                  </span>
                                )}
                              </div>
                              <p className="pf-onboard-card-desc">{prov.subtitle}</p>
                            </div>
                          );
                        })}
                      </div>

                      <div className="pf-onboard-config-panel">
                        {activeApiMeta.id === "openai_compatible" ? (
                          <>
                            <div className="pf-onboard-field">
                              <div className="pf-onboard-field-head">
                                <label htmlFor="pf-compat-url">Base URL</label>
                                <div className="pf-onboard-preset-row">
                                  {COMPAT_PRESETS.map((preset) => (
                                    <button
                                      key={preset.id}
                                      type="button"
                                      className={`pf-chip-btn ${
                                        baseUrlInput === preset.baseUrl ? "active" : ""
                                      }`}
                                      onClick={() => {
                                        setBaseUrlInput(preset.baseUrl);
                                        if (!compatModelInput.trim()) {
                                          setCompatModelInput(preset.model);
                                        }
                                        markLLMDirty();
                                      }}
                                    >
                                      {preset.label}
                                    </button>
                                  ))}
                                </div>
                              </div>
                              <input
                                id="pf-compat-url"
                                type="text"
                                placeholder="http://127.0.0.1:11434/v1"
                                value={baseUrlInput}
                                onChange={(e) => {
                                  setBaseUrlInput(e.target.value);
                                  markLLMDirty();
                                }}
                              />
                            </div>

                            <div className="pf-onboard-form-two">
                              <div className="pf-onboard-field">
                                <label htmlFor="pf-compat-model">模型名称</label>
                                <input
                                  id="pf-compat-model"
                                  type="text"
                                  placeholder={activeApiMeta.modelPlaceholder}
                                  value={compatModelInput}
                                  onChange={(e) => {
                                    setCompatModelInput(e.target.value);
                                    markLLMDirty();
                                  }}
                                />
                              </div>
                              <div className="pf-onboard-field">
                                <div className="pf-onboard-field-head">
                                  <label htmlFor="pf-compat-key">API Key</label>
                                  {hasSavedKeyFor("openai") && (
                                    <span className="pf-onboard-saved-hint">
                                      已保存 · {maskedKeyFor("openai") || "••••"}
                                    </span>
                                  )}
                                </div>
                                <div className="pf-onboard-input-wrap">
                                  <input
                                    id="pf-compat-key"
                                    type={showApiKey ? "text" : "password"}
                                    placeholder={
                                      hasSavedKeyFor("openai")
                                        ? "留空保持不变"
                                        : activeApiMeta.keyPlaceholder
                                    }
                                    value={apiKeyInput}
                                    onChange={(e) => {
                                      setApiKeyInput(e.target.value);
                                      markLLMDirty();
                                    }}
                                  />
                                  <button
                                    type="button"
                                    className="pf-onboard-eye-btn"
                                    onClick={() => setShowApiKey((v) => !v)}
                                    aria-label={showApiKey ? "隐藏 API Key" : "显示 API Key"}
                                  >
                                    {showApiKey ? <EyeOff size={14} /> : <Eye size={14} />}
                                  </button>
                                </div>
                              </div>
                            </div>
                          </>
                        ) : (
                          <>
                            <div className="pf-onboard-field">
                              <div className="pf-onboard-field-head">
                                <label htmlFor="pf-api-key">API Key</label>
                                <div className="pf-onboard-preset-row">
                                  {hasSavedKeyFor(activeApiMeta.keyKind) && (
                                    <span className="pf-onboard-saved-hint">
                                      已保存 · {maskedKeyFor(activeApiMeta.keyKind) || "••••"}
                                    </span>
                                  )}
                                  {activeApiMeta.keyUrl && (
                                    <button
                                      type="button"
                                      className="pf-focus-inline-btn"
                                      onClick={() => openExternalAuthUrl(activeApiMeta.keyUrl!)}
                                    >
                                      <ExternalLink size={11} />
                                      <span>前往获取 Key</span>
                                    </button>
                                  )}
                                </div>
                              </div>
                              <div className="pf-onboard-input-wrap">
                                <input
                                  id="pf-api-key"
                                  type={showApiKey ? "text" : "password"}
                                  placeholder={
                                    hasSavedKeyFor(activeApiMeta.keyKind)
                                      ? "留空保持不变"
                                      : activeApiMeta.keyPlaceholder
                                  }
                                  value={apiKeyInput}
                                  onChange={(e) => {
                                    setApiKeyInput(e.target.value);
                                    markLLMDirty();
                                  }}
                                />
                                <button
                                  type="button"
                                  className="pf-onboard-eye-btn"
                                  onClick={() => setShowApiKey((v) => !v)}
                                  aria-label={showApiKey ? "隐藏 API Key" : "显示 API Key"}
                                >
                                  {showApiKey ? <EyeOff size={14} /> : <Eye size={14} />}
                                </button>
                              </div>
                            </div>

                            <div className="pf-onboard-field">
                              <div className="pf-onboard-field-head">
                                <label htmlFor="pf-api-model">默认模型</label>
                                <div className="pf-onboard-preset-row">
                                  {activeApiMeta.modelPresets.map((m) => (
                                    <button
                                      key={m}
                                      type="button"
                                      className={`pf-chip-btn ${tier2ModelInput === m ? "active" : ""}`}
                                      onClick={() => {
                                        setTier2ModelInput(m);
                                        markLLMDirty();
                                      }}
                                    >
                                      {m}
                                    </button>
                                  ))}
                                </div>
                              </div>
                              <input
                                id="pf-api-model"
                                type="text"
                                placeholder={activeApiMeta.modelPlaceholder}
                                value={tier2ModelInput}
                                onChange={(e) => {
                                  setTier2ModelInput(e.target.value);
                                  markLLMDirty();
                                }}
                              />
                            </div>
                          </>
                        )}
                      </div>
                    </>
                  )}

                  {/* Auto Detection Mode */}
                  {modeTab === "auto" && (
                    <div className="pf-onboard-config-panel">
                      <div className="pf-onboard-auto-head">
                        <Cpu size={16} />
                        <div>
                          <strong>自动路由</strong>
                          <p>优先本机 CLI，其次已配置的 API Key。</p>
                        </div>
                      </div>
                      <div className="pf-onboard-auto-chips">
                        {CLI_PROVIDERS.map((cli) => {
                          const cliInfo = detect?.clis?.[cli.id];
                          const installed = Boolean(cliInfo?.installed);
                          const loggedIn = cliInfo?.logged_in === true;
                          const chipClass = loggedIn ? "ok" : installed ? "warn" : "";
                          const dotClass = loggedIn ? "ok" : installed ? "warn" : "muted";
                          const stateText = loggedIn ? "已登录" : installed ? "待登录" : "未安装";
                          return (
                            <button
                              key={cli.id}
                              type="button"
                              className={`pf-onboard-env-chip clickable ${chipClass}`}
                              onClick={() => {
                                setModeTab("cli");
                                selectProviderCard(cli.id, { autoTriggerAuth: true });
                              }}
                              title="点击配置或拉起验证"
                            >
                              <span className={`pf-onboard-live-dot ${dotClass}`} />
                              <span>{cli.name}</span>
                              <span className="pf-onboard-env-state">{stateText}</span>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {/* Collapsible Advanced Model Params */}
                  <div className="pf-onboard-disclosure">
                    <button
                      type="button"
                      className="pf-onboard-disclosure-btn"
                      aria-expanded={showAdvancedLLM}
                      onClick={() => setShowAdvancedLLM((v) => !v)}
                    >
                      <ChevronDown
                        size={14}
                        className={`pf-onboard-chev ${showAdvancedLLM ? "open" : ""}`}
                      />
                      <span>高级参数</span>
                    </button>
                    {showAdvancedLLM && (
                      <div className="pf-onboard-disclosure-body">
                        <div className="pf-onboard-form-two">
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-clibin">CLI 路径</label>
                            <input
                              id="pf-adv-clibin"
                              type="text"
                              placeholder="自动查找"
                              value={cliBinInput}
                              onChange={(e) => {
                                setCliBinInput(e.target.value);
                                markLLMDirty();
                              }}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-t1">初筛模型</label>
                            <input
                              id="pf-adv-t1"
                              type="text"
                              placeholder="默认"
                              value={tier1ModelInput}
                              onChange={(e) => {
                                setTier1ModelInput(e.target.value);
                                markLLMDirty();
                              }}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-t2">精读模型</label>
                            <input
                              id="pf-adv-t2"
                              type="text"
                              placeholder="默认"
                              value={tier2ModelInput}
                              onChange={(e) => {
                                setTier2ModelInput(e.target.value);
                                markLLMDirty();
                              }}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-deep">深度推理模型</label>
                            <input
                              id="pf-adv-deep"
                              type="text"
                              placeholder="默认"
                              value={deepModelInput}
                              onChange={(e) => {
                                setDeepModelInput(e.target.value);
                                markLLMDirty();
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    )}
                  </div>

                  {/* Save + Live Connection Test Action Row */}
                  <div className="pf-onboard-action-row">
                    <div className="pf-onboard-action-btns">
                      <button
                        type="button"
                        className="pf-pill-btn ai"
                        onClick={() => void handleSaveLLM(false)}
                        disabled={savingLLM}
                      >
                        {savingLLM ? <Loader2 size={13} className="spin" /> : <Check size={13} />}
                        <span>{savingLLM ? "保存中..." : "保存配置"}</span>
                      </button>
                      <button
                        type="button"
                        className="pf-pill-btn"
                        onClick={() => void handleTestLLM()}
                        disabled={testingLLM}
                      >
                        {testingLLM ? <Loader2 size={13} className="spin" /> : <Zap size={13} />}
                        <span>{testingLLM ? "测试中..." : "测试连接"}</span>
                      </button>
                    </div>

                    {testResult && (
                      <div
                        className={`pf-onboard-test-result ${testResult.ok ? "ok" : "err"}`}
                        role="status"
                      >
                        {testResult.ok ? (
                          <>
                            <CheckCircle2 size={14} />
                            <span>
                              ✓ {testResult.display_name} 连接正常
                              {testResult.latency_ms > 0 ? ` (${testResult.latency_ms}ms)` : ""}
                            </span>
                          </>
                        ) : (
                          <>
                            <AlertCircle size={14} />
                            <div className="pf-onboard-test-err-text">
                              <strong>连接失败：{testResult.error || "未收到有效响应"}</strong>
                              <span>{selectedCliTestTip}</span>
                              {testResult.need_auth && CLI_IDS.has(selectedProvider) && (
                                <div className="pf-onboard-test-cta">
                                  <button
                                    type="button"
                                    className="pf-pill-btn ai"
                                    onClick={() =>
                                      void startCLIAuthFlow(selectedProvider, { forceReauth: true })
                                    }
                                  >
                                    <LogIn size={12} />
                                    <span>立即拉起验证界面</span>
                                  </button>
                                </div>
                              )}
                              {testResult.need_install &&
                                CLI_IDS.has(selectedProvider) &&
                                detect?.clis?.[selectedProvider]?.can_auto_install && (
                                  <div className="pf-onboard-test-cta">
                                    <button
                                      type="button"
                                      className="pf-pill-btn ai"
                                      onClick={() => void startCLIInstallFlow(selectedProvider)}
                                    >
                                      <Download size={12} />
                                      <span>一键安装并登录</span>
                                    </button>
                                  </div>
                                )}
                            </div>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* ================= STEP 2: LOCAL STORAGE & DESKTOP PET ================= */}
              {step === 2 && (
                <div className="pf-onboard-section">
                  <div className="pf-onboard-grid">
                    <div
                      role="button"
                      tabIndex={0}
                      className={`pf-onboard-card ${storageMode === "local" ? "selected" : ""}`}
                      onClick={() => void handleSelectStorageMode("local")}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          void handleSelectStorageMode("local");
                        }
                      }}
                    >
                      <div className="pf-onboard-card-top">
                        <span className="pf-onboard-card-title">
                          <HardDrive size={15} strokeWidth={1.9} />
                          <span>仅存放在本地</span>
                        </span>
                        <span className={`pf-onboard-card-state ${storageMode === "local" ? "ok" : ""}`}>
                          默认
                        </span>
                      </div>
                      <p className="pf-onboard-card-desc">
                        SQLite、向量索引与文献归档全部保存在本机，不依赖云端，不开放内网端口。
                      </p>
                      {settings?.storage?.data_dir && (
                        <code className="pf-onboard-card-path">{settings.storage.data_dir}</code>
                      )}
                    </div>

                    <div
                      role="button"
                      tabIndex={0}
                      className={`pf-onboard-card ${storageMode === "local_with_gdrive" ? "selected" : ""}`}
                      onClick={() => void handleSelectStorageMode("local_with_gdrive")}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          void handleSelectStorageMode("local_with_gdrive");
                        }
                      }}
                    >
                      <div className="pf-onboard-card-top">
                        <span className="pf-onboard-card-title">
                          <Cloud size={15} strokeWidth={1.9} />
                          <span>本地 + Google Drive 备份</span>
                        </span>
                        <span
                          className={`pf-onboard-card-state ${
                            settings?.storage?.gdrive_configured ? "ok" : ""
                          }`}
                        >
                          {settings?.storage?.gdrive_configured ? "已配置" : "可选"}
                        </span>
                      </div>
                      <p className="pf-onboard-card-desc">
                        数据库仍在本地运行，额外支持通过 rclone 单向备份快照与 PDF/笔记到你的 Google Drive。
                      </p>
                    </div>
                  </div>

                  {storageMode === "local_with_gdrive" && (
                    <form className="pf-onboard-config-panel" onSubmit={handleSaveGdriveStorage}>
                      <div className="pf-onboard-env-bar">
                        <div className="pf-onboard-env-chips">
                          <span
                            className={`pf-onboard-env-chip ${
                              detect?.rclone_installed ? "ok" : "warn"
                            }`}
                          >
                            <span
                              className={`pf-onboard-live-dot ${
                                detect?.rclone_installed ? "ok" : "warn"
                              }`}
                            />
                            <span>rclone</span>
                            <span className="pf-onboard-env-state">
                              {detect?.rclone_installed ? "已安装" : "未安装"}
                            </span>
                          </span>
                        </div>
                        <button
                          type="button"
                          className="pf-focus-inline-btn"
                          onClick={() => void refreshDetect()}
                          disabled={detecting}
                        >
                          <RefreshCw size={11} className={detecting ? "spin" : ""} />
                          <span>刷新</span>
                        </button>
                      </div>

                      <div className="pf-onboard-field">
                        <label htmlFor="pf-gdrive-remote">rclone 远端路径</label>
                        <input
                          id="pf-gdrive-remote"
                          type="text"
                          placeholder="gdrive:PaperFlow（先在终端运行 rclone config 绑定）"
                          value={gdriveRemote}
                          onChange={(e) => setGdriveRemote(e.target.value)}
                        />
                      </div>

                      <div className="pf-onboard-action-row">
                        <div className="pf-onboard-action-btns">
                          <button
                            type="submit"
                            className="pf-pill-btn ai"
                            disabled={savingStorage || !gdriveRemote.trim()}
                          >
                            {savingStorage ? (
                              <Loader2 size={13} className="spin" />
                            ) : (
                              <Check size={13} />
                            )}
                            <span>{savingStorage ? "保存中..." : "保存远端路径"}</span>
                          </button>
                          <button
                            type="button"
                            className="pf-pill-btn"
                            disabled={syncingDrive || !settings?.storage?.gdrive_configured}
                            onClick={() => void handleRunGdriveSync(true)}
                          >
                            {syncingDrive ? (
                              <Loader2 size={13} className="spin" />
                            ) : (
                              <Zap size={13} />
                            )}
                            <span>预检测试</span>
                          </button>
                          <button
                            type="button"
                            className="pf-pill-btn"
                            disabled={syncingDrive || !settings?.storage?.gdrive_configured}
                            onClick={() => void handleRunGdriveSync(false)}
                          >
                            <Cloud size={13} />
                            <span>立即备份</span>
                          </button>
                        </div>
                      </div>
                    </form>
                  )}

                  {storageResult && (
                    <div
                      className={`pf-onboard-test-result ${storageResult.ok ? "ok" : "err"}`}
                      role="status"
                    >
                      {storageResult.ok ? <CheckCircle2 size={14} /> : <AlertCircle size={14} />}
                      <span>{storageResult.message}</span>
                    </div>
                  )}

                  <div className={`pf-onboard-toggle-card ${petEnabled ? "active" : ""}`}>
                    <div className="pf-onboard-toggle-left">
                      <span className="pf-onboard-feature-icon" aria-hidden="true">
                        <Smile size={20} strokeWidth={1.9} />
                      </span>
                      <div className="pf-onboard-toggle-copy">
                        <strong>桌面研究小宠物</strong>
                        <p>悬浮交互伙伴，可随时拖拽或隐藏。</p>
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={petEnabled}
                      aria-label={petEnabled ? "关闭桌面研究小宠物" : "启用桌面研究小宠物"}
                      className={`pf-focus-switch pf-onboard-switch ${petEnabled ? "on" : ""}`}
                      disabled={savingPet}
                      onClick={() => void handleTogglePet()}
                    >
                      <span className="pf-focus-switch-thumb" />
                    </button>
                  </div>
                </div>
              )}

              {/* ================= STEP 3: X (TWITTER) & RSSHUB ================= */}
              {step === 3 && (
                <div className="pf-onboard-section">
                  <div className={`pf-onboard-toggle-card ${xEnabled ? "active" : ""}`}>
                    <div className="pf-onboard-toggle-left">
                      <span className="pf-onboard-feature-icon" aria-hidden="true">
                        <Radio size={20} strokeWidth={1.9} />
                      </span>
                      <div className="pf-onboard-toggle-copy">
                        <strong>追踪 X (Twitter)</strong>
                        <p>通过本地 RSSHub 或 X API 抓取关注账号。</p>
                      </div>
                    </div>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={xEnabled}
                      aria-label={xEnabled ? "关闭 X 动态追踪" : "开启 X 动态追踪"}
                      className={`pf-focus-switch pf-onboard-switch ${xEnabled ? "on" : ""}`}
                      disabled={savingXToggle}
                      onClick={() => void handleToggleX()}
                    >
                      <span className="pf-focus-switch-thumb" />
                    </button>
                  </div>

                  {!xEnabled ? (
                    <p className="pf-onboard-quiet-note">
                      已关闭，仅抓取 arXiv、Hugging Face、博客与 GitHub。
                    </p>
                  ) : (
                    <>
                      {/* Live Environment Status Chips */}
                      <div className="pf-onboard-env-bar">
                        <div className="pf-onboard-env-chips">
                          <span className={`pf-onboard-env-chip ${dockerReady ? "ok" : "warn"}`}>
                            <span className={`pf-onboard-live-dot ${dockerReady ? "ok" : "warn"}`} />
                            <span>Docker</span>
                            <span className="pf-onboard-env-state">
                              {dockerReady ? "就绪" : "未安装"}
                            </span>
                          </span>
                          <span className={`pf-onboard-env-chip ${rsshubOnline ? "ok" : ""}`}>
                            <span className={`pf-onboard-live-dot ${rsshubOnline ? "ok" : "muted"}`} />
                            <span>RSSHub</span>
                            <span className="pf-onboard-env-state">
                              {rsshubOnline ? "运行中" : "未启动"}
                            </span>
                          </span>
                          <span className={`pf-onboard-env-chip ${rsshubTokenReady ? "ok" : "warn"}`}>
                            <span
                              className={`pf-onboard-live-dot ${rsshubTokenReady ? "ok" : "warn"}`}
                            />
                            <span>auth_token</span>
                            <span className="pf-onboard-env-state">
                              {rsshubTokenReady ? "已导入" : "未导入"}
                            </span>
                          </span>
                        </div>
                        <button
                          type="button"
                          className="pf-focus-inline-btn"
                          onClick={() => void refreshDetect()}
                          disabled={detecting}
                        >
                          <RefreshCw size={11} className={detecting ? "spin" : ""} />
                          <span>刷新</span>
                        </button>
                      </div>

                      {/* Concise Collapsible Cookie Import Steps (open by default only when unconfigured) */}
                      <div className="pf-onboard-disclosure">
                        <button
                          type="button"
                          className="pf-onboard-disclosure-btn"
                          aria-expanded={showCookieGuide}
                          onClick={() => setShowCookieGuide((v) => !v)}
                        >
                          <ChevronDown
                            size={14}
                            className={`pf-onboard-chev ${showCookieGuide ? "open" : ""}`}
                          />
                          <span>如何获取 auth_token</span>
                        </button>
                        {showCookieGuide && (
                          <div className="pf-onboard-disclosure-body">
                            <ol className="pf-onboard-steps-list">
                              <li>
                                <span className="pf-step-num">1</span>
                                <span>
                                  浏览器登录 <code>x.com</code>
                                </span>
                              </li>
                              <li>
                                <span className="pf-step-num">2</span>
                                <span>
                                  <kbd className="pf-kbd inline">F12</kbd> →{" "}
                                  <strong>Application</strong> → <strong>Cookies</strong> →{" "}
                                  <code>https://x.com</code>
                                </span>
                              </li>
                              <li>
                                <span className="pf-step-num">3</span>
                                <span>
                                  复制 <code>auth_token</code> 的 <strong>Value</strong> 粘贴至下方
                                </span>
                              </li>
                            </ol>
                          </div>
                        )}
                      </div>

                      {/* Local RSSHub Form */}
                      <form className="pf-onboard-config-panel" onSubmit={handleConfigureRSSHub}>
                        <div className="pf-onboard-field">
                          <div className="pf-onboard-field-head">
                            <label htmlFor="pf-x-auth-token">auth_token</label>
                            {rsshubTokenReady && (
                              <span className="pf-onboard-saved-hint">已导入</span>
                            )}
                          </div>
                          <div className="pf-onboard-input-wrap">
                            <input
                              id="pf-x-auth-token"
                              type={showXToken ? "text" : "password"}
                              placeholder={rsshubTokenReady ? "留空保持不变" : "粘贴 auth_token"}
                              value={xAuthToken}
                              onChange={(e) => setXAuthToken(e.target.value)}
                            />
                            <button
                              type="button"
                              className="pf-onboard-eye-btn"
                              onClick={() => setShowXToken((v) => !v)}
                              aria-label={showXToken ? "隐藏 auth_token" : "显示 auth_token"}
                            >
                              {showXToken ? <EyeOff size={14} /> : <Eye size={14} />}
                            </button>
                          </div>
                        </div>

                        <div className="pf-onboard-form-two">
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-x-proxy">代理（可选）</label>
                            <input
                              id="pf-x-proxy"
                              type="text"
                              placeholder="http://host.docker.internal:7890"
                              value={proxyUri}
                              onChange={(e) => setProxyUri(e.target.value)}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-rsshub-url">RSSHub 地址</label>
                            <input
                              id="pf-rsshub-url"
                              type="text"
                              placeholder="http://127.0.0.1:1200"
                              value={rsshubBaseUrl}
                              onChange={(e) => setRsshubBaseUrl(e.target.value)}
                            />
                          </div>
                        </div>

                        <label className="pf-checkbox">
                          <input
                            type="checkbox"
                            checked={startDocker}
                            onChange={(e) => setStartDocker(e.target.checked)}
                          />
                          <span>启动 / 重启本地 Docker RSSHub</span>
                        </label>

                        <div className="pf-onboard-action-row">
                          <div className="pf-onboard-action-btns">
                            <button
                              type="submit"
                              className="pf-pill-btn ai"
                              disabled={savingRSSHub}
                            >
                              {savingRSSHub ? (
                                <Loader2 size={13} className="spin" />
                              ) : (
                                <Server size={13} />
                              )}
                              <span>
                                {savingRSSHub
                                  ? "配置中..."
                                  : startDocker
                                    ? "保存并启动 RSSHub"
                                    : "保存配置"}
                              </span>
                            </button>
                            {rsshubResult?.ok && onTriggerSync && (
                              <button
                                type="button"
                                className="pf-pill-btn"
                                onClick={() => {
                                  onTriggerSync();
                                  onClose();
                                }}
                              >
                                <RefreshCw size={12} />
                                <span>立即同步</span>
                              </button>
                            )}
                          </div>
                        </div>

                        {rsshubResult && (
                          <div
                            className={`pf-onboard-test-result ${rsshubResult.ok ? "ok" : "err"}`}
                            role="status"
                          >
                            {rsshubResult.ok ? (
                              <CheckCircle2 size={14} />
                            ) : (
                              <AlertCircle size={14} />
                            )}
                            <div className="pf-onboard-test-err-text">
                              <strong>{rsshubResult.message}</strong>
                              {rsshubResult.docker_output && (
                                <pre className="pf-onboard-docker-log">
                                  {rsshubResult.docker_output.slice(0, 600)}
                                </pre>
                              )}
                            </div>
                          </div>
                        )}
                      </form>

                      {/* Collapsible Official X API v2 Bearer Token */}
                      <div className="pf-onboard-disclosure">
                        <button
                          type="button"
                          className="pf-onboard-disclosure-btn"
                          aria-expanded={showXApiSection}
                          onClick={() => setShowXApiSection((v) => !v)}
                        >
                          <ChevronDown
                            size={14}
                            className={`pf-onboard-chev ${showXApiSection ? "open" : ""}`}
                          />
                          <span>X API v2 Bearer Token</span>
                          {settings?.x.has_x_bearer_token && (
                            <span className="pf-onboard-badge green">已配置</span>
                          )}
                        </button>
                        {showXApiSection && (
                          <div className="pf-onboard-disclosure-body">
                            <div className="pf-onboard-field">
                              <div className="pf-onboard-inline-submit">
                                <div className="pf-onboard-input-wrap" style={{ flex: 1 }}>
                                  <input
                                    id="pf-x-bearer"
                                    type={showXBearer ? "text" : "password"}
                                    placeholder={
                                      settings?.x.has_x_bearer_token
                                        ? "留空保持不变"
                                        : "Bearer Token"
                                    }
                                    value={xBearerToken}
                                    onChange={(e) => setXBearerToken(e.target.value)}
                                  />
                                  <button
                                    type="button"
                                    className="pf-onboard-eye-btn"
                                    onClick={() => setShowXBearer((v) => !v)}
                                    aria-label={showXBearer ? "隐藏 Bearer Token" : "显示 Bearer Token"}
                                  >
                                    {showXBearer ? <EyeOff size={14} /> : <Eye size={14} />}
                                  </button>
                                </div>
                                <button
                                  type="button"
                                  className="pf-pill-btn"
                                  disabled={!xBearerToken.trim() || savingXBearer}
                                  onClick={() => void handleSaveXBearer()}
                                >
                                  {savingXBearer ? (
                                    <Loader2 size={12} className="spin" />
                                  ) : (
                                    <KeyRound size={12} />
                                  )}
                                  <span>保存</span>
                                </button>
                              </div>
                            </div>
                          </div>
                        )}
                      </div>
                    </>
                  )}
                </div>
              )}
            </>
          )}
        </div>

        {/* Sticky Frosted Glass Footer */}
        <div className="pf-onboard-footer">
          <div className="pf-onboard-footer-left">
            {step === 1 ? (
              <button type="button" className="pf-pill-btn" onClick={onClose}>
                稍后设置
              </button>
            ) : (
              <button
                type="button"
                className="pf-pill-btn"
                onClick={() => setStep((s) => (s > 1 ? ((s - 1) as WizardStep) : s))}
              >
                <ChevronLeft size={14} />
                <span>上一步</span>
              </button>
            )}
          </div>

          <div className="pf-onboard-footer-right">
            {step < 3 ? (
              <button
                type="button"
                className="pf-pill-btn ai"
                onClick={() => void handleNextStep()}
                disabled={savingLLM}
              >
                {savingLLM && <Loader2 size={13} className="spin" />}
                <span>下一步</span>
                <ChevronRight size={14} />
              </button>
            ) : (
              <button
                type="button"
                className="pf-pill-btn ai"
                onClick={() => void handleFinish()}
                disabled={completing || savingLLM}
              >
                {completing ? <Loader2 size={13} className="spin" /> : <Check size={14} />}
                <span>{isFirstRun ? "完成" : "保存"}</span>
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};

export default OnboardingModal;
