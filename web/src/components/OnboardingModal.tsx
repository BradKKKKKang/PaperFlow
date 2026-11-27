import React, { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Cpu,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  Radio,
  RefreshCw,
  Server,
  Settings,
  Shield,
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
  DetectedEnvResponse,
  LLMTestResult,
  RSSHubConfigureResult,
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
  subtitle: string;
  loginCmd: string;
  installHint: string;
}

interface APIProviderMeta {
  id: string;
  name: string;
  subtitle: string;
  keyKind: "openai" | "anthropic" | "gemini";
  keyPlaceholder: string;
  modelPresets: string[];
  modelPlaceholder: string;
}

const CLI_PROVIDERS: ReadonlyArray<CLIProviderMeta> = [
  {
    id: "claude_code",
    name: "Claude Code",
    subtitle: "复用本机 Claude Pro / Max 订阅，免单独买 API",
    loginCmd: "claude login",
    installHint: "在终端运行 claude login 完成授权后再点击测试连通性",
  },
  {
    id: "codex_cli",
    name: "Codex CLI",
    subtitle: "复用 ChatGPT Plus / Pro / Team 账号额度",
    loginCmd: "codex login",
    installHint: "在终端运行 codex login 登录 ChatGPT 账号后再测试",
  },
  {
    id: "gemini_cli",
    name: "Gemini CLI",
    subtitle: "使用 Google 账号登录，免单独申请 API Key",
    loginCmd: "gemini",
    installHint: "在终端首次运行 gemini 按提示完成 Google 账号授权",
  },
  {
    id: "agy_cli",
    name: "Antigravity CLI",
    subtitle: "复用本机 Antigravity CLI 登录态与模型路由",
    loginCmd: "agy",
    installHint: "在终端确认 agy 已登录且可正常响应后再测试",
  },
];

const API_PROVIDERS: ReadonlyArray<APIProviderMeta> = [
  {
    id: "openai_api",
    name: "OpenAI API",
    subtitle: "GPT-4.1 / o4-mini 官方接口",
    keyKind: "openai",
    keyPlaceholder: "sk-proj-...",
    modelPresets: ["gpt-4.1-mini", "gpt-4.1", "o4-mini"],
    modelPlaceholder: "可选覆盖，如 gpt-4.1-mini 或 gpt-4.1",
  },
  {
    id: "anthropic_api",
    name: "Anthropic API",
    subtitle: "Claude Sonnet / Opus 官方接口",
    keyKind: "anthropic",
    keyPlaceholder: "sk-ant-...",
    modelPresets: ["claude-sonnet-4-5", "claude-opus-4-1"],
    modelPlaceholder: "可选覆盖，如 claude-sonnet-4-5",
  },
  {
    id: "gemini_api",
    name: "Gemini API",
    subtitle: "Gemini 2.5 Flash / Pro 官方接口",
    keyKind: "gemini",
    keyPlaceholder: "AIza...",
    modelPresets: ["gemini-2.5-flash", "gemini-2.5-pro"],
    modelPlaceholder: "可选覆盖，如 gemini-2.5-flash",
  },
  {
    id: "openai_compatible",
    name: "OpenAI 兼容接口",
    subtitle: "Ollama 本地模型 / DeepSeek / OpenRouter",
    keyKind: "openai",
    keyPlaceholder: "本地 Ollama 可留空，云端服务填写 API Key",
    modelPresets: [],
    modelPlaceholder: "如 qwen2.5:14b / deepseek-chat",
  },
];

const COMPAT_PRESETS: ReadonlyArray<{
  id: string;
  label: string;
  baseUrl: string;
  model: string;
}> = [
  {
    id: "ollama",
    label: "Ollama (127.0.0.1:11434/v1)",
    baseUrl: "http://127.0.0.1:11434/v1",
    model: "qwen2.5:14b",
  },
  {
    id: "deepseek",
    label: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
  },
  {
    id: "openrouter",
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    model: "anthropic/claude-sonnet-4",
  },
];

const CLI_IDS = new Set(CLI_PROVIDERS.map((p) => p.id));
const API_IDS = new Set(API_PROVIDERS.map((p) => p.id));

async function copyTextSafe(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // fall back to execCommand on non-HTTPS LAN hosts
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

  // Step 2: Pet state
  const [petEnabled, setPetEnabled] = useState<boolean>(true);
  const [savingPet, setSavingPet] = useState(false);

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
        setSelectedProvider(effectiveProv);
        setInitialProvider(effectiveProv);

        const inferred = inferModeFromProvider(effectiveProv);
        // On first run with auto & at least one installed CLI, highlight that detected CLI right away
        if (isFirstRun && inferred === "auto" && envRes) {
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
        setPetEnabled(appRes.pet_enabled);
        setXEnabled(appRes.x_enabled);
        setRsshubBaseUrl(appRes.x.rsshub_base_url || envRes?.rsshub_base_url || "http://127.0.0.1:1200");
        setLlmDirty(false);
      }
      if (envRes) {
        setDetect(envRes);
        setStartDocker(Boolean(envRes.docker_installed));
        if (!appRes?.x.rsshub_base_url && envRes.rsshub_base_url) {
          setRsshubBaseUrl(envRes.rsshub_base_url);
        }
      }
    },
    [isFirstRun]
  );

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [appRes, envRes] = await Promise.all([
        api.appSettings().catch(() => null),
        api.detectEnv().catch(() => null),
      ]);
      hydrateFromResponses(appRes, envRes);
    } finally {
      setLoading(false);
    }
  }, [hydrateFromResponses]);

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
      onNotify(`环境检测失败: ${(err as Error).message}`, "err");
    } finally {
      setDetecting(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    setStep(1);
    setTestResult(null);
    setRsshubResult(null);
    setApiKeyInput("");
    setShowApiKey(false);
    setXAuthToken("");
    setShowXToken(false);
    setXBearerToken("");
    setShowXBearer(false);
    setShowAdvancedLLM(false);
    setShowXApiSection(false);
    void loadAll();
  }, [open, loadAll]);

  if (!open) return null;

  const handleCopy = async (key: string, value: string) => {
    const ok = await copyTextSafe(value);
    if (ok) {
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey((cur) => (cur === key ? null : cur)), 1800);
    } else {
      onNotify("复制失败，请手动选中命令复制", "err");
    }
  };

  const selectProviderCard = (nextProvider: string) => {
    setSelectedProvider(nextProvider);
    setTestResult(null);
    setLlmDirty(true);
    if (nextProvider !== initialProvider) {
      // Avoid carrying model names or API keys across incompatible providers
      setApiKeyInput("");
      setTier1ModelInput("");
      setTier2ModelInput("");
      setDeepModelInput("");
      if (nextProvider !== "openai_compatible") {
        setCompatModelInput("");
      }
    } else if (settings) {
      setTier1ModelInput(settings.llm.tier1_model || "");
      setTier2ModelInput(settings.llm.tier2_model || "");
      setDeepModelInput(settings.llm.deep_model || "");
      setCompatModelInput(
        nextProvider === "openai_compatible"
          ? settings.llm.tier2_model || settings.llm.tier1_model || ""
          : ""
      );
    }
  };

  const handleSwitchModeTab = (nextMode: LLMModeTab) => {
    setModeTab(nextMode);
    if (nextMode === "auto") {
      selectProviderCard("auto");
    } else if (nextMode === "cli") {
      if (!CLI_IDS.has(selectedProvider)) {
        const firstInstalled = CLI_PROVIDERS.find((c) => detect?.clis?.[c.id]?.installed);
        selectProviderCard(firstInstalled?.id || "claude_code");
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

  const handleToggleX = async () => {
    if (savingXToggle) return;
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

  const installedCliCount = CLI_PROVIDERS.filter((c) => detect?.clis?.[c.id]?.installed).length;
  const llmConfigured = Boolean(settings?.llm.configured);
  const rsshubTokenReady = Boolean(
    detect?.rsshub_token_configured ?? settings?.x.rsshub_token_configured
  );
  const rsshubOnline = Boolean(detect?.rsshub_reachable);
  const dockerReady = Boolean(detect?.docker_installed);

  const selectedCliTestTip =
    activeCliMeta?.installHint ||
    (selectedProvider === "auto"
      ? "请先在终端登录任一 CLI（如 claude login / codex login / gemini），或切换到 API Key 模式"
      : "请检查 API Key、模型名称与网络代理设置后重试");

  return (
    <div
      className="pf-modal-backdrop"
      onClick={onClose}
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
              { id: 1 as const, label: "1. AI 模型接入", done: llmConfigured },
              { id: 2 as const, label: "2. 桌面小宠物", done: step > 2 || !isFirstRun },
              {
                id: 3 as const,
                label: "3. X 动态与 RSSHub",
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
                            当前已接入 <strong>{settings.llm.display_name}</strong>
                            <span className="pf-onboard-status-meta">
                              （{settings.llm.auth_mode === "cli" ? "CLI 账号直连" : "API 模式"}）
                            </span>
                          </>
                        ) : (
                          <>
                            尚未接入 AI 模型
                            <span className="pf-onboard-status-meta">
                              （本机已检测到 {installedCliCount} 个可用 CLI）
                            </span>
                          </>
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
                      <span>重新检测</span>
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
                        <span>CLI 账号直连（免单独买 API）</span>
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={modeTab === "api"}
                        className={modeTab === "api" ? "active" : ""}
                        onClick={() => handleSwitchModeTab("api")}
                      >
                        <KeyRound size={12} />
                        <span>API Key / 本地模型</span>
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={modeTab === "auto"}
                        className={modeTab === "auto" ? "active" : ""}
                        onClick={() => handleSwitchModeTab("auto")}
                      >
                        <Zap size={12} />
                        <span>自动检测 (Auto)</span>
                      </button>
                    </div>
                  </div>

                  {/* CLI 2x2 Grid */}
                  {modeTab === "cli" && (
                    <>
                      <div className="pf-onboard-grid">
                        {CLI_PROVIDERS.map((cli) => {
                          const info = detect?.clis?.[cli.id];
                          const installed = Boolean(info?.installed);
                          const selected = selectedProvider === cli.id;
                          const copyId = `cli:${cli.id}`;
                          return (
                            <div
                              key={cli.id}
                              role="button"
                              tabIndex={0}
                              className={`pf-onboard-card ${selected ? "selected" : ""}`}
                              onClick={() => selectProviderCard(cli.id)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter" || e.key === " ") {
                                  e.preventDefault();
                                  selectProviderCard(cli.id);
                                }
                              }}
                            >
                              <div className="pf-onboard-card-top">
                                <div className="pf-onboard-card-title">
                                  <Terminal size={14} />
                                  <strong>{cli.name}</strong>
                                </div>
                                <span
                                  className={`pf-onboard-card-state ${installed ? "ok" : ""}`}
                                >
                                  <span
                                    className={`pf-onboard-live-dot ${installed ? "ok" : "muted"}`}
                                    aria-hidden="true"
                                  />
                                  <span>{installed ? "已安装" : "未安装"}</span>
                                </span>
                              </div>
                              <p className="pf-onboard-card-desc">{cli.subtitle}</p>
                              <div className="pf-onboard-cmd-row">
                                <code className="pf-onboard-cmd">{cli.loginCmd}</code>
                                <button
                                  type="button"
                                  className="pf-onboard-copy-btn"
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    void handleCopy(copyId, cli.loginCmd);
                                  }}
                                  title={`复制登录命令：${cli.loginCmd}`}
                                >
                                  {copiedKey === copyId ? <Check size={11} /> : <Copy size={11} />}
                                  <span>{copiedKey === copyId ? "已复制" : "复制"}</span>
                                </button>
                              </div>
                              {installed && info?.path && (
                                <span className="pf-onboard-card-path" title={info.path}>
                                  {info.path}
                                </span>
                              )}
                            </div>
                          );
                        })}
                      </div>

                      {activeCliMeta && (
                        <div className="pf-onboard-hint-box">
                          <Terminal size={14} />
                          <div>
                            <strong>{activeCliMeta.name} 使用说明：</strong>
                            <span>
                              {detect?.clis?.[activeCliMeta.id]?.hint || activeCliMeta.installHint}
                            </span>
                          </div>
                        </div>
                      )}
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
                                <label htmlFor="pf-compat-url">接口地址 (Base URL)</label>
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
                                        setLlmDirty(true);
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
                                  setLlmDirty(true);
                                }}
                              />
                            </div>

                            <div className="pf-onboard-form-two">
                              <div className="pf-onboard-field">
                                <label htmlFor="pf-compat-model">模型名称 (Model Name)</label>
                                <input
                                  id="pf-compat-model"
                                  type="text"
                                  placeholder={activeApiMeta.modelPlaceholder}
                                  value={compatModelInput}
                                  onChange={(e) => {
                                    setCompatModelInput(e.target.value);
                                    setLlmDirty(true);
                                  }}
                                />
                              </div>
                              <div className="pf-onboard-field">
                                <label htmlFor="pf-compat-key">API Key（本地模型可留空）</label>
                                <div className="pf-onboard-input-wrap">
                                  <input
                                    id="pf-compat-key"
                                    type={showApiKey ? "text" : "password"}
                                    placeholder={
                                      hasSavedKeyFor("openai")
                                        ? `已保存 (${maskedKeyFor("openai") || "****"})，留空保持不变`
                                        : activeApiMeta.keyPlaceholder
                                    }
                                    value={apiKeyInput}
                                    onChange={(e) => {
                                      setApiKeyInput(e.target.value);
                                      setLlmDirty(true);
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
                                <label htmlFor="pf-api-key">{activeApiMeta.name} Key</label>
                                {hasSavedKeyFor(activeApiMeta.keyKind) && (
                                  <span className="pf-onboard-saved-hint">
                                    已保存：{maskedKeyFor(activeApiMeta.keyKind) || "••••••••"}（留空保持不变）
                                  </span>
                                )}
                              </div>
                              <div className="pf-onboard-input-wrap">
                                <input
                                  id="pf-api-key"
                                  type={showApiKey ? "text" : "password"}
                                  placeholder={
                                    hasSavedKeyFor(activeApiMeta.keyKind)
                                      ? "留空沿用已保存的 Key，或粘贴新 Key 覆盖"
                                      : activeApiMeta.keyPlaceholder
                                  }
                                  value={apiKeyInput}
                                  onChange={(e) => {
                                    setApiKeyInput(e.target.value);
                                    setLlmDirty(true);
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
                                <label htmlFor="pf-api-model">默认模型（可选覆盖）</label>
                                <div className="pf-onboard-preset-row">
                                  {activeApiMeta.modelPresets.map((m) => (
                                    <button
                                      key={m}
                                      type="button"
                                      className={`pf-chip-btn ${tier2ModelInput === m ? "active" : ""}`}
                                      onClick={() => {
                                        setTier2ModelInput(m);
                                        setLlmDirty(true);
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
                                  setLlmDirty(true);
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
                          <strong>自动路由模式 (Auto)</strong>
                          <p>
                            PaperFlow 会自动按「已登录的本机 CLI（Claude Code / Codex / Gemini /
                            Antigravity）→ 已配置的 API Key」顺序择优接入，无需手动指定。
                          </p>
                        </div>
                      </div>
                      <div className="pf-onboard-auto-chips">
                        {CLI_PROVIDERS.map((cli) => {
                          const ok = Boolean(detect?.clis?.[cli.id]?.installed);
                          return (
                            <button
                              key={cli.id}
                              type="button"
                              className={`pf-onboard-env-chip clickable ${ok ? "ok" : ""}`}
                              onClick={() => {
                                setModeTab("cli");
                                selectProviderCard(cli.id);
                              }}
                              title="点击固定使用该 CLI"
                            >
                              <span className={`pf-onboard-live-dot ${ok ? "ok" : "muted"}`} />
                              <span>{cli.name}</span>
                              <span className="pf-onboard-env-state">{ok ? "已安装" : "未安装"}</span>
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
                      <span>高级模型参数（可选）</span>
                    </button>
                    {showAdvancedLLM && (
                      <div className="pf-onboard-disclosure-body">
                        <div className="pf-onboard-form-two">
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-clibin">自定义 CLI 可执行路径 (cli_bin)</label>
                            <input
                              id="pf-adv-clibin"
                              type="text"
                              placeholder="留空自动从 PATH 查找"
                              value={cliBinInput}
                              onChange={(e) => {
                                setCliBinInput(e.target.value);
                                setLlmDirty(true);
                              }}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-t1">Tier-1 初筛与评分模型</label>
                            <input
                              id="pf-adv-t1"
                              type="text"
                              placeholder="留空使用默认轻量模型"
                              value={tier1ModelInput}
                              onChange={(e) => {
                                setTier1ModelInput(e.target.value);
                                setLlmDirty(true);
                              }}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-t2">Tier-2 精读与问答模型</label>
                            <input
                              id="pf-adv-t2"
                              type="text"
                              placeholder="留空使用默认主力模型"
                              value={tier2ModelInput}
                              onChange={(e) => {
                                setTier2ModelInput(e.target.value);
                                setLlmDirty(true);
                              }}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-adv-deep">Deep 深度推理模型</label>
                            <input
                              id="pf-adv-deep"
                              type="text"
                              placeholder="留空使用默认深度推理模型"
                              value={deepModelInput}
                              onChange={(e) => {
                                setDeepModelInput(e.target.value);
                                setLlmDirty(true);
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
                        <span>{savingLLM ? "保存中..." : "保存模型配置"}</span>
                      </button>
                      <button
                        type="button"
                        className="pf-pill-btn"
                        onClick={() => void handleTestLLM()}
                        disabled={testingLLM}
                      >
                        {testingLLM ? <Loader2 size={13} className="spin" /> : <Zap size={13} />}
                        <span>{testingLLM ? "测试中..." : "测试连通性"}</span>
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
                            </div>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* ================= STEP 2: DESKTOP RESEARCH PET ================= */}
              {step === 2 && (
                <div className="pf-onboard-section">
                  <div className={`pf-onboard-toggle-card ${petEnabled ? "active" : ""}`}>
                    <div className="pf-onboard-toggle-left">
                      <span className="pf-onboard-feature-icon" aria-hidden="true">
                        <Smile size={20} strokeWidth={1.9} />
                      </span>
                      <div className="pf-onboard-toggle-copy">
                        <strong>启用桌面研究小宠物</strong>
                        <p>
                          一只轻盈的交互式研究伙伴，会随阅读、AI 思考与后台精读队列实时响应，也可随时拖拽或收起。
                        </p>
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

                  <div className="pf-onboard-feature-grid">
                    <div className="pf-onboard-mini-card">
                      <strong>实时状态陪伴</strong>
                      <p>阅读论文、AI 问答思考或后台生成架构图时，小宠物会同步切换专注、思考与完成表情。</p>
                    </div>
                    <div className="pf-onboard-mini-card">
                      <strong>自由拖拽与收纳</strong>
                      <p>可拖动停靠在屏幕任意舒适位置，或一键收纳到边缘，永不遮挡正文与问答胶囊。</p>
                    </div>
                    <div className="pf-onboard-mini-card">
                      <strong>多形态自由定制</strong>
                      <p>支持点击切换多种外观形态与配色；关闭后界面完全隐藏小宠物，保持极致零干扰阅读。</p>
                    </div>
                  </div>

                  {!petEnabled && (
                    <div className="pf-onboard-hint-box calm">
                      <Smile size={14} />
                      <span>
                        已关闭桌面研究小宠物，PaperFlow 将保持极简专注的纯阅读界面。之后随时可在左上角「设置」中重新开启。
                      </span>
                    </div>
                  )}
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
                        <strong>开启 X (Twitter) 前沿账号与主题追踪</strong>
                        <p>
                          通过本机免费自托管 RSSHub 抓取顶会作者、机器人实验室与一线研究者的最新技术帖。
                        </p>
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
                    <div className="pf-onboard-hint-box calm">
                      <CheckCircle2 size={15} />
                      <div>
                        <strong>不配置 X 也可完整使用 PaperFlow</strong>
                        <p style={{ margin: "4px 0 0" }}>
                          arXiv 每日新论文、Hugging Face Daily Papers、顶级实验室官方博客（Physical
                          Intelligence、DeepMind、NVIDIA 等）以及 GitHub Releases
                          均已开箱即用。未来想追踪 X 动态时，随时从左上角「设置」重新开启即可。
                        </p>
                      </div>
                    </div>
                  ) : (
                    <>
                      {/* Live Environment Status Chips */}
                      <div className="pf-onboard-env-bar">
                        <div className="pf-onboard-env-chips">
                          <span className={`pf-onboard-env-chip ${dockerReady ? "ok" : "warn"}`}>
                            <span className={`pf-onboard-live-dot ${dockerReady ? "ok" : "warn"}`} />
                            <span>Docker</span>
                            <span className="pf-onboard-env-state">
                              {dockerReady ? "已就绪" : "未安装"}
                            </span>
                          </span>
                          <span className={`pf-onboard-env-chip ${rsshubOnline ? "ok" : ""}`}>
                            <span className={`pf-onboard-live-dot ${rsshubOnline ? "ok" : "muted"}`} />
                            <span>
                              本地 RSSHub ({(rsshubBaseUrl || "127.0.0.1:1200").replace(/^https?:\/\//, "")})
                            </span>
                            <span className="pf-onboard-env-state">
                              {rsshubOnline ? "运行中" : "未启动"}
                            </span>
                          </span>
                          <span className={`pf-onboard-env-chip ${rsshubTokenReady ? "ok" : "warn"}`}>
                            <span
                              className={`pf-onboard-live-dot ${rsshubTokenReady ? "ok" : "warn"}`}
                            />
                            <span>X auth_token</span>
                            <span className="pf-onboard-env-state">
                              {rsshubTokenReady ? "已导入" : "待导入"}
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
                          <span>刷新状态</span>
                        </button>
                      </div>

                      {/* Step-by-Step Cookie Import Guide */}
                      <div className="pf-onboard-guide-card">
                        <div className="pf-onboard-guide-head">
                          <Shield size={14} />
                          <strong>免费本地 RSSHub + Cookie auth_token 导入指南</strong>
                        </div>
                        <ol className="pf-onboard-steps-list">
                          <li>
                            <span className="pf-step-num">1</span>
                            <span>
                              建议准备一个 X 小号，在浏览器登录 <code>https://x.com</code>
                            </span>
                          </li>
                          <li>
                            <span className="pf-step-num">2</span>
                            <span>
                              按 <kbd className="pf-kbd inline">F12</kbd> 打开开发者工具 →{" "}
                              <strong>Application</strong>（应用）→ <strong>Cookies</strong> →{" "}
                              <code>https://x.com</code>
                            </span>
                          </li>
                          <li>
                            <span className="pf-step-num">3</span>
                            <span>
                              找到名为 <code>auth_token</code> 的条目，复制其 <strong>Value</strong>
                              （约 40 位十六进制字符，无需账号密码）
                            </span>
                          </li>
                          <li>
                            <span className="pf-step-num">4</span>
                            <span>
                              粘贴到下方输入框，点击「保存 Token 并启动本地 RSSHub」（仅写入本机{" "}
                              <code>deploy/rsshub/.env</code>，权限 <code>600</code>，绝不上传云端或仓库）
                            </span>
                          </li>
                        </ol>
                      </div>

                      {/* Local RSSHub Form */}
                      <form className="pf-onboard-config-panel" onSubmit={handleConfigureRSSHub}>
                        <div className="pf-onboard-field">
                          <div className="pf-onboard-field-head">
                            <label htmlFor="pf-x-auth-token">X Cookie auth_token</label>
                            {rsshubTokenReady && (
                              <span className="pf-onboard-saved-hint">
                                已导入本机，留空可沿用当前 Token
                              </span>
                            )}
                          </div>
                          <div className="pf-onboard-input-wrap">
                            <input
                              id="pf-x-auth-token"
                              type={showXToken ? "text" : "password"}
                              placeholder={
                                rsshubTokenReady
                                  ? "已配置 auth_token（留空保持不变，或粘贴新值更新）"
                                  : "粘贴约 40 位十六进制 auth_token..."
                              }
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
                            <label htmlFor="pf-x-proxy">代理地址 PROXY_URI（可选）</label>
                            <input
                              id="pf-x-proxy"
                              type="text"
                              placeholder="http://host.docker.internal:7890"
                              value={proxyUri}
                              onChange={(e) => setProxyUri(e.target.value)}
                            />
                          </div>
                          <div className="pf-onboard-field">
                            <label htmlFor="pf-rsshub-url">RSSHub 服务地址</label>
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
                          <span>
                            同时通过 Docker Compose 启动/重启本地 RSSHub
                            {!dockerReady ? "（未检测到 Docker，可先仅保存配置）" : ""}
                          </span>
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
                                    ? "保存 Token 并启动本地 RSSHub"
                                    : "保存 Token 并配置 RSSHub"}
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

                      {/* Manual CLI Command Snippet */}
                      <div className="pf-onboard-manual-cmd">
                        <span className="pf-meta-muted">也可在终端手动导入：</span>
                        <div className="pf-onboard-cmd-row">
                          <code className="pf-onboard-cmd">
                            ./deploy/rsshub/set-x-token.sh &lt;YOUR_AUTH_TOKEN&gt;
                          </code>
                          <button
                            type="button"
                            className="pf-onboard-copy-btn"
                            onClick={() =>
                              void handleCopy(
                                "rsshub-script",
                                "./deploy/rsshub/set-x-token.sh <YOUR_AUTH_TOKEN>"
                              )
                            }
                          >
                            {copiedKey === "rsshub-script" ? (
                              <Check size={11} />
                            ) : (
                              <Copy size={11} />
                            )}
                            <span>{copiedKey === "rsshub-script" ? "已复制" : "复制"}</span>
                          </button>
                        </div>
                      </div>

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
                          <span>或者使用官方 X API v2 Bearer Token</span>
                          {settings?.x.has_x_bearer_token && (
                            <span className="pf-onboard-badge green">已配置</span>
                          )}
                        </button>
                        {showXApiSection && (
                          <div className="pf-onboard-disclosure-body">
                            <div className="pf-onboard-field">
                              <label htmlFor="pf-x-bearer">X API v2 Bearer Token</label>
                              <div className="pf-onboard-inline-submit">
                                <div className="pf-onboard-input-wrap" style={{ flex: 1 }}>
                                  <input
                                    id="pf-x-bearer"
                                    type={showXBearer ? "text" : "password"}
                                    placeholder={
                                      settings?.x.has_x_bearer_token
                                        ? "已保存 Bearer Token，粘贴新值可覆盖"
                                        : "粘贴官方 X Developer Portal 的 Bearer Token..."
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
                                  <span>保存 Token</span>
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
                <span>{isFirstRun ? "完成并进入 PaperFlow" : "完成并保存"}</span>
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};

export default OnboardingModal;
