const {
  app,
  BrowserWindow,
  Menu,
  Tray,
  dialog,
  ipcMain,
  nativeImage,
  nativeTheme,
  net,
  Notification,
  protocol,
  shell,
} = require("electron");
const { spawn } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const nodeNet = require("net");
const os = require("os");
const path = require("path");
const { pathToFileURL } = require("url");

const IS_MAC = process.platform === "darwin";
const LOCAL_HOST = "127.0.0.1";
const APP_ORIGIN = "app://paperflow";
const SMOKE_TEST = process.argv.includes("--smoke-test");

// Register privileged local app:// scheme BEFORE app ready (no HTTP web server needed,
// stable localStorage origin across AppImage mounts, secure context for clipboard API)
protocol.registerSchemesAsPrivileged([
  {
    scheme: "app",
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      corsEnabled: true,
      stream: true,
    },
  },
]);

let mainWindow = null;
let tray = null;
let isQuitting = false;
let config = null;

// Private per-launch local Python IPC sidecar (ephemeral 127.0.0.1 port + random token)
let backendUrl = "";
let ipcToken = "";
let backendProc = null;
let backendStarting = false;
let backendReady = false;
let backendError = "";
let backendLogs = [];
let resolvedRepoRoot = "";

function configPath() {
  return path.join(app.getPath("userData"), "config.json");
}

function isValidPaperFlowRoot(dir) {
  if (!dir) return false;
  try {
    const resolved = path.resolve(dir);
    return (
      fs.existsSync(path.join(resolved, "paperflow", "api.py")) ||
      fs.existsSync(path.join(resolved, "config.yaml"))
    );
  } catch {
    return false;
  }
}

function loadConfig() {
  const fallback = {
    repoRoot: "",
    minimizeToTray: !IS_MAC,
    zoomFactor: 1.0,
    windowBounds: {
      width: 1440,
      height: 920,
      isMaximized: false,
    },
  };
  try {
    const raw = fs.readFileSync(configPath(), "utf8");
    const parsed = JSON.parse(raw);
    return {
      ...fallback,
      repoRoot: typeof parsed.repoRoot === "string" ? parsed.repoRoot : "",
      minimizeToTray:
        typeof parsed.minimizeToTray === "boolean"
          ? parsed.minimizeToTray
          : fallback.minimizeToTray,
      zoomFactor:
        typeof parsed.zoomFactor === "number" ? parsed.zoomFactor : fallback.zoomFactor,
      windowBounds: {
        ...fallback.windowBounds,
        ...(parsed.windowBounds || {}),
      },
    };
  } catch {
    return fallback;
  }
}

function saveConfig(next) {
  config = { ...config, ...next };
  delete config.serverUrl;
  try {
    fs.mkdirSync(path.dirname(configPath()), { recursive: true });
    fs.writeFileSync(configPath(), JSON.stringify(config, null, 2), "utf8");
  } catch (err) {
    console.error("Failed to save config:", err);
  }
}

function compareSemverDesc(a, b) {
  const parse = (v) => {
    const m = String(v || "").trim().match(/^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?/);
    return m ? [Number(m[1] || 0), Number(m[2] || 0), Number(m[3] || 0)] : [0, 0, 0];
  };
  const pa = parse(a);
  const pb = parse(b);
  for (let i = 0; i < 3; i += 1) {
    if (pb[i] !== pa[i]) return pb[i] - pa[i];
  }
  return String(b).localeCompare(String(a));
}

function discoverNodeManagerBins(home) {
  const dirs = [];
  const nvmVersionsDir = path.join(home, ".nvm", "versions", "node");
  try {
    if (fs.existsSync(nvmVersionsDir)) {
      const versions = fs
        .readdirSync(nvmVersionsDir)
        .filter((name) => fs.existsSync(path.join(nvmVersionsDir, name, "bin")))
        .sort(compareSemverDesc);

      // Prefer ~/.nvm/alias/default if it resolves to an installed version
      let preferred = "";
      const aliasFile = path.join(home, ".nvm", "alias", "default");
      if (fs.existsSync(aliasFile)) {
        let cur = fs.readFileSync(aliasFile, "utf8").trim();
        const seen = new Set();
        while (cur && !seen.has(cur)) {
          seen.add(cur);
          const nextAlias = path.join(home, ".nvm", "alias", cur);
          if (fs.existsSync(nextAlias) && fs.statSync(nextAlias).isFile()) {
            cur = fs.readFileSync(nextAlias, "utf8").trim();
          } else {
            break;
          }
        }
        preferred = cur.replace(/^v/, "");
      }
      if (preferred) {
        const match = versions.find((v) => {
          const norm = v.replace(/^v/, "");
          return norm === preferred || norm.startsWith(`${preferred}.`);
        });
        if (match) dirs.push(path.join(nvmVersionsDir, match, "bin"));
      }
      for (const v of versions) {
        const b = path.join(nvmVersionsDir, v, "bin");
        if (!dirs.includes(b)) dirs.push(b);
      }
    }
  } catch {}

  for (const fnmBase of [
    path.join(home, ".fnm", "node-versions"),
    path.join(home, ".local", "share", "fnm", "node-versions"),
    path.join(home, "Library", "Application Support", "fnm", "node-versions"),
  ]) {
    try {
      if (!fs.existsSync(fnmBase)) continue;
      const versions = fs
        .readdirSync(fnmBase)
        .filter((name) => fs.existsSync(path.join(fnmBase, name, "installation", "bin")))
        .sort(compareSemverDesc);
      for (const v of versions) {
        dirs.push(path.join(fnmBase, v, "installation", "bin"));
      }
    } catch {}
  }

  return dirs;
}

function buildAugmentedPath() {
  const home = os.homedir();
  const extra = [
    path.join(home, ".local", "bin"),
    path.join(home, "bin"),
    path.join(home, ".gemini", "antigravity-cli", "bin"),
    ...discoverNodeManagerBins(home),
    path.join(home, ".volta", "bin"),
    path.join(home, ".local", "share", "pnpm"),
    path.join(home, "Library", "pnpm"),
    path.join(home, ".npm-global", "bin"),
    path.join(home, ".yarn", "bin"),
    path.join(home, ".bun", "bin"),
    path.join(home, ".asdf", "shims"),
    path.join(home, ".mise", "shims"),
    path.join(home, ".local", "share", "mise", "shims"),
    path.join(home, ".nodenv", "shims"),
    path.join(home, ".cargo", "bin"),
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
  ].filter((p) => {
    try {
      return fs.existsSync(p);
    } catch {
      return false;
    }
  });
  const existing = (process.env.PATH || "").split(path.delimiter).filter(Boolean);
  const merged = [];
  for (const entry of [...extra, ...existing]) {
    if (entry && !merged.includes(entry)) {
      merged.push(entry);
    }
  }
  return merged.join(path.delimiter);
}

function discoverRepoRoot() {
  const home = os.homedir();
  const candidates = [
    process.env.PAPERFLOW_ROOT,
    path.resolve(__dirname, ".."),
    config?.repoRoot,
    path.join(home, "paperflow"),
    path.join(home, "PaperFlow"),
  ].filter(Boolean);

  for (const cand of candidates) {
    if (isValidPaperFlowRoot(cand)) {
      const resolved = path.resolve(cand);
      resolvedRepoRoot = resolved;
      if (config && config.repoRoot !== resolved) {
        saveConfig({ repoRoot: resolved });
      }
      return resolved;
    }
  }
  return "";
}

function resolveRendererDir() {
  const root = resolvedRepoRoot || discoverRepoRoot();
  const candidates = [
    path.join(__dirname, "renderer"),
    path.resolve(__dirname, "..", "web", "dist"),
    root ? path.join(root, "web", "dist") : "",
  ].filter(Boolean);

  for (const dir of candidates) {
    if (fs.existsSync(path.join(dir, "index.html"))) {
      return dir;
    }
  }
  return "";
}

function getLocalDataDir() {
  const root = resolvedRepoRoot || discoverRepoRoot();
  if (root) {
    return path.join(root, "data");
  }
  return path.join(app.getPath("userData"), "data");
}

function resolveBackendCommand(repoRoot, port) {
  if (repoRoot) {
    const venvCli = path.join(repoRoot, ".venv", "bin", "paperflow");
    if (fs.existsSync(venvCli)) {
      return {
        command: venvCli,
        args: ["engine", "--port", String(port)],
        cwd: repoRoot,
      };
    }
    const venvPy = path.join(repoRoot, ".venv", "bin", "python");
    if (fs.existsSync(venvPy)) {
      return {
        command: venvPy,
        args: ["-m", "paperflow.cli", "engine", "--port", String(port)],
        cwd: repoRoot,
      };
    }
  }

  // Fallback to paperflow CLI installed on PATH (e.g., pipx / Homebrew / global venv)
  const pathDirs = buildAugmentedPath().split(path.delimiter).filter(Boolean);
  for (const dir of pathDirs) {
    const candidate = path.join(dir, "paperflow");
    try {
      const real = fs.realpathSync(candidate);
      if (
        fs.existsSync(candidate) &&
        !real.includes("PaperFlow.AppImage") &&
        !real.includes("PaperFlow-runtime") &&
        !real.includes("PaperFlow.app") &&
        !real.includes("app.asar")
      ) {
        return {
          command: candidate,
          args: ["engine", "--port", String(port)],
          cwd: repoRoot || os.homedir(),
        };
      }
    } catch {}
  }

  return null;
}

function appendBackendLog(chunk) {
  const lines = String(chunk || "")
    .split(/\r?\n/)
    .map((l) => l.trimEnd())
    .filter(Boolean);
  if (lines.length === 0) return;
  backendLogs.push(...lines);
  if (backendLogs.length > 50) {
    backendLogs = backendLogs.slice(-50);
  }
}

function getAppIconPath(size = 256) {
  const candidate = path.join(__dirname, "assets", "icons", `${size}x${size}.png`);
  if (fs.existsSync(candidate)) return candidate;
  const master = path.join(__dirname, "assets", "icon.png");
  if (fs.existsSync(master)) return master;
  const fallback = path.join(__dirname, "assets", "icons", "512x512.png");
  return fs.existsSync(fallback) ? fallback : undefined;
}

function isInternalAppUrl(targetUrl) {
  try {
    const parsed = new URL(targetUrl);
    if (parsed.origin === APP_ORIGIN) return true;
    if (parsed.protocol === "file:") return true;
    return false;
  } catch {
    return false;
  }
}

function registerAppProtocol() {
  protocol.handle("app", (request) => {
    const rendererDir = resolveRendererDir();
    if (!rendererDir) {
      return new Response("PaperFlow renderer bundle not found. Run `npm run build` in web/.", {
        status: 500,
        headers: { "Content-Type": "text/plain; charset=utf-8" },
      });
    }
    const parsed = new URL(request.url);
    let relPath = decodeURIComponent(parsed.pathname || "/").replace(/^\/+/, "");
    if (!relPath) relPath = "index.html";

    const rootResolved = path.resolve(rendererDir);
    let targetPath = path.resolve(rootResolved, relPath);
    if (targetPath !== rootResolved && !targetPath.startsWith(rootResolved + path.sep)) {
      return new Response("Forbidden", { status: 403 });
    }
    if (!fs.existsSync(targetPath) || fs.statSync(targetPath).isDirectory()) {
      targetPath = path.join(rootResolved, "index.html");
    }
    return net.fetch(pathToFileURL(targetPath).toString());
  });
}

async function probeLocalHealth(url, token, timeoutMs = 1500) {
  if (!url) return { ok: false, status: 0, latencyMs: 0, error: "引擎未启动" };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const started = Date.now();
  try {
    const headers = { Accept: "application/json" };
    if (token) headers["X-PaperFlow-Token"] = token;
    const res = await fetch(`${url}/api/health`, {
      method: "GET",
      signal: controller.signal,
      headers,
    });
    const latencyMs = Date.now() - started;
    if (!res.ok) {
      return { ok: false, status: res.status, latencyMs, error: `HTTP ${res.status}` };
    }
    const data = await res.json().catch(() => ({}));
    if (data?.status !== "ok" || !data?.stats) {
      return { ok: false, status: res.status, latencyMs, error: "本地引擎返回异常" };
    }
    return {
      ok: true,
      status: res.status,
      latencyMs,
      totalItems: data?.stats?.total_items ?? null,
    };
  } catch (err) {
    return {
      ok: false,
      status: 0,
      latencyMs: Date.now() - started,
      error: err?.name === "AbortError" ? "连接超时" : String(err?.message || err),
    };
  } finally {
    clearTimeout(timer);
  }
}

function allocateEphemeralLoopbackPort() {
  return new Promise((resolve, reject) => {
    const srv = nodeNet.createServer();
    srv.unref();
    srv.once("error", reject);
    srv.listen(0, LOCAL_HOST, () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

function stopManagedBackend() {
  if (!backendProc) return;
  const proc = backendProc;
  backendProc = null;
  backendReady = false;
  try {
    proc.kill("SIGTERM");
    setTimeout(() => {
      try {
        if (!proc.killed) proc.kill("SIGKILL");
      } catch {}
    }, 2500).unref();
  } catch {}
}

async function ensureLocalBackend({ forceRestart = false } = {}) {
  if (forceRestart) {
    stopManagedBackend();
    await new Promise((r) => setTimeout(r, 300));
  }

  if (backendProc && backendReady && !forceRestart) {
    const health = await probeLocalHealth(backendUrl, ipcToken, 1200);
    if (health.ok) {
      return { ok: true, url: backendUrl, health };
    }
    stopManagedBackend();
  }

  const repoRoot = discoverRepoRoot();
  const rendererDir = resolveRendererDir();
  if (!rendererDir) {
    backendStarting = false;
    backendReady = false;
    backendError =
      "未找到内置前端资源（desktop/renderer 或 web/dist）。请先运行 `cd web && npm install && npm run build` 或打包脚本。";
    return { ok: false, error: backendError };
  }

  const ephemeralPort = await allocateEphemeralLoopbackPort();
  const launch = resolveBackendCommand(repoRoot, ephemeralPort);
  if (!launch) {
    backendStarting = false;
    backendReady = false;
    backendError = repoRoot
      ? `已在 ${repoRoot} 找到项目目录，但未检测到 .venv/bin/paperflow。请先在项目目录执行 \`uv sync\` 或 \`pip install -e .\`。`
      : "未检测到本地 PaperFlow 项目目录。请点击下方「选择项目目录...」指向你克隆的 paperflow 仓库。";
    return { ok: false, error: backendError };
  }

  ipcToken = crypto.randomBytes(32).toString("hex");
  backendUrl = `http://${LOCAL_HOST}:${ephemeralPort}`;
  backendStarting = true;
  backendReady = false;
  backendError = "";
  backendLogs = [];

  const env = {
    ...process.env,
    PATH: buildAugmentedPath(),
    PAPERFLOW_HOST: LOCAL_HOST,
    PAPERFLOW_PORT: String(ephemeralPort),
    PAPERFLOW_IPC_TOKEN: ipcToken,
    PYTHONUNBUFFERED: "1",
  };
  if (repoRoot) {
    env.PAPERFLOW_ROOT = repoRoot;
  }

  let exitedEarly = null;
  const child = spawn(launch.command, launch.args, {
    cwd: launch.cwd,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  backendProc = child;

  child.stdout?.on("data", appendBackendLog);
  child.stderr?.on("data", appendBackendLog);
  child.once("error", (err) => {
    exitedEarly = `启动本地引擎进程失败: ${err.message}`;
    appendBackendLog(exitedEarly);
  });
  child.once("exit", (code, signal) => {
    if (backendProc === child) {
      backendProc = null;
      backendReady = false;
    }
    if (!isQuitting && !exitedEarly) {
      exitedEarly = `本地引擎异常退出 (code=${code ?? "null"}, signal=${signal ?? "none"})`;
      appendBackendLog(exitedEarly);
    }
  });

  // Poll private loopback engine until ready (max 30s for first-run model/index warm-up)
  const deadline = Date.now() + 30000;
  while (Date.now() < deadline) {
    if (exitedEarly) {
      backendStarting = false;
      backendReady = false;
      backendError = exitedEarly;
      return { ok: false, error: backendError };
    }
    const probe = await probeLocalHealth(backendUrl, ipcToken, 1200);
    if (probe.ok) {
      backendStarting = false;
      backendReady = true;
      backendError = "";
      return { ok: true, url: backendUrl, health: probe };
    }
    await new Promise((r) => setTimeout(r, 350));
  }

  backendStarting = false;
  backendReady = false;
  backendError = "本地 PaperFlow 引擎启动超时（超过 30 秒），请检查 Python 虚拟环境。";
  stopManagedBackend();
  return { ok: false, error: backendError };
}

function showNotification(title, body) {
  try {
    if (Notification.isSupported()) {
      new Notification({
        title,
        body,
        icon: getAppIconPath(128),
      }).show();
    }
  } catch {}
}

function openInAppSettings() {
  if (!mainWindow || mainWindow.isDestroyed()) {
    createMainWindow();
    return;
  }
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
  mainWindow.webContents
    .executeJavaScript("window.dispatchEvent(new CustomEvent('paperflow:open-settings'))")
    .catch(() => {});
}

async function triggerSyncFromMenu() {
  if (!backendReady || !backendUrl) {
    showNotification("PaperFlow", "本地引擎正在启动，请稍候再试。");
    return;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const headers = { "Content-Type": "application/json" };
    if (ipcToken) headers["X-PaperFlow-Token"] = ipcToken;
    const res = await fetch(`${backendUrl}/api/ingest/run?sync=false`, {
      method: "POST",
      headers,
      body: JSON.stringify({}),
      signal: controller.signal,
    });
    if (res.ok) {
      showNotification("PaperFlow", "已触发本地论文与资讯源同步，稍后界面将自动刷新。");
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.reload();
      }
    } else {
      showNotification("PaperFlow 同步失败", `本地引擎返回 HTTP ${res.status}`);
    }
  } catch (err) {
    showNotification(
      "PaperFlow 本地引擎暂未就绪",
      `请稍候重试 (${err?.message || "连接异常"})`
    );
  } finally {
    clearTimeout(timer);
  }
}

function loadStatusScreen({ mode = "starting", reason = "" } = {}) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const offlinePath = path.join(__dirname, "offline.html");
  mainWindow.loadFile(offlinePath, {
    query: {
      mode,
      dataDir: getLocalDataDir(),
      error: reason || "",
    },
  });
}

async function loadPaperFlowApp({ forceFresh = false, forceRestart = false } = {}) {
  if (!mainWindow || mainWindow.isDestroyed()) return;

  if (!backendReady || forceRestart) {
    loadStatusScreen({ mode: "starting" });
    const started = await ensureLocalBackend({ forceRestart });
    if (!started.ok) {
      loadStatusScreen({ mode: "error", reason: started.error || "本地引擎启动失败" });
      return;
    }
  }

  try {
    const currentUrl = mainWindow.webContents.getURL() || "";
    if (forceFresh && currentUrl.startsWith(APP_ORIGIN)) {
      mainWindow.webContents.reloadIgnoringCache();
    } else {
      await mainWindow.loadURL(`${APP_ORIGIN}/index.html`);
    }
    if (config.zoomFactor && config.zoomFactor !== 1.0) {
      mainWindow.webContents.setZoomFactor(config.zoomFactor);
    }
  } catch (err) {
    loadStatusScreen({ mode: "error", reason: err?.message || "加载本地应用界面失败" });
  }
}

function toggleMainWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) {
    createMainWindow();
    return;
  }
  if (mainWindow.isVisible() && !mainWindow.isMinimized()) {
    mainWindow.hide();
  } else {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  }
  refreshTrayMenu();
}

function openLocalDataDir() {
  const dir = getLocalDataDir();
  try {
    fs.mkdirSync(dir, { recursive: true });
  } catch {}
  shell.openPath(dir);
}

async function promptSelectRepoRoot() {
  const res = await dialog.showOpenDialog(mainWindow || undefined, {
    title: "选择 PaperFlow 本地项目目录",
    message: "请选择包含 paperflow/ 与 config.yaml 的本地仓库目录",
    properties: ["openDirectory"],
  });
  if (res.canceled || !res.filePaths?.[0]) {
    return { ok: false, canceled: true };
  }
  const picked = path.resolve(res.filePaths[0]);
  if (!isValidPaperFlowRoot(picked)) {
    return {
      ok: false,
      error: `所选目录未包含 paperflow/api.py 或 config.yaml：${picked}`,
    };
  }
  resolvedRepoRoot = picked;
  saveConfig({ repoRoot: picked });
  await loadPaperFlowApp({ forceFresh: true, forceRestart: true });
  return { ok: backendReady, repoRoot: picked, error: backendError };
}

function refreshTrayMenu() {
  if (!tray) return;
  const isVisible = Boolean(mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible());
  const menu = Menu.buildFromTemplate([
    {
      label: isVisible ? "隐藏窗口" : "显示 PaperFlow",
      click: () => toggleMainWindow(),
    },
    { type: "separator" },
    {
      label: "立即同步论文源",
      click: () => triggerSyncFromMenu(),
    },
    {
      label: "偏好设置（AI 模型 / 存储 / X）...",
      click: () => openInAppSettings(),
    },
    {
      label: "打开本地数据目录",
      click: () => openLocalDataDir(),
    },
    {
      label: "重新加载界面",
      click: () => loadPaperFlowApp({ forceFresh: true }),
    },
    {
      label: "召唤 / 重置桌面小宠物",
      click: () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          if (mainWindow.isMinimized()) mainWindow.restore();
          mainWindow.show();
          mainWindow.focus();
          mainWindow.webContents
            .executeJavaScript("window.dispatchEvent(new CustomEvent('paperflow:summon-mascot'))")
            .catch(() => {});
        }
      },
    },
    { type: "separator" },
    ...(!IS_MAC
      ? [
          {
            label: "关闭窗口时最小化到托盘",
            type: "checkbox",
            checked: Boolean(config.minimizeToTray),
            click: (item) => {
              saveConfig({ minimizeToTray: Boolean(item.checked) });
              refreshTrayMenu();
            },
          },
          { type: "separator" },
        ]
      : []),
    {
      label: "退出 PaperFlow",
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ]);
  tray.setContextMenu(menu);
}

function createTray() {
  if (IS_MAC) return; // On macOS, Dock + native Menu Bar is the standard primary UX
  const iconPath = getAppIconPath(32) || getAppIconPath(64);
  if (!iconPath) return;
  try {
    const img = nativeImage.createFromPath(iconPath).resize({ width: 22, height: 22 });
    tray = new Tray(img);
    tray.setToolTip("PaperFlow — Local Robotics & AI Research");
    tray.on("click", () => toggleMainWindow());
    tray.on("double-click", () => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.show();
        mainWindow.focus();
      }
    });
    refreshTrayMenu();
  } catch (err) {
    console.warn("System tray unavailable:", err?.message || err);
  }
}

function buildAppMenu() {
  const appSubmenu = [
    ...(IS_MAC ? [{ role: "about", label: "关于 PaperFlow" }, { type: "separator" }] : []),
    {
      label: "偏好设置...",
      accelerator: "CmdOrCtrl+,",
      click: () => openInAppSettings(),
    },
    {
      label: "立即同步论文源",
      accelerator: "CmdOrCtrl+Shift+S",
      click: () => triggerSyncFromMenu(),
    },
    {
      label: "打开本地数据目录",
      click: () => openLocalDataDir(),
    },
    {
      label: "选择本地项目目录...",
      click: () => void promptSelectRepoRoot(),
    },
    {
      label: "重启本地引擎",
      click: () => loadPaperFlowApp({ forceFresh: true, forceRestart: true }),
    },
    { type: "separator" },
    ...(IS_MAC
      ? [
          { role: "services", label: "服务" },
          { type: "separator" },
          { role: "hide", label: "隐藏 PaperFlow" },
          { role: "hideOthers", label: "隐藏其他" },
          { role: "unhide", label: "全部显示" },
          { type: "separator" },
        ]
      : []),
    {
      label: "退出 PaperFlow",
      accelerator: "CmdOrCtrl+Q",
      click: () => {
        isQuitting = true;
        app.quit();
      },
    },
  ];

  const template = [
    {
      label: "PaperFlow",
      submenu: appSubmenu,
    },
    {
      label: "编辑",
      submenu: [
        { role: "undo", label: "撤销" },
        { role: "redo", label: "重做" },
        { type: "separator" },
        { role: "cut", label: "剪切" },
        { role: "copy", label: "复制" },
        { role: "paste", label: "粘贴" },
        { role: "selectAll", label: "全选" },
      ],
    },
    {
      label: "视图",
      submenu: [
        {
          label: "重新加载",
          accelerator: "CmdOrCtrl+R",
          click: () => loadPaperFlowApp({ forceFresh: true }),
        },
        {
          label: "强制刷新",
          accelerator: "CmdOrCtrl+Shift+R",
          click: () => mainWindow?.webContents.reloadIgnoringCache(),
        },
        { type: "separator" },
        {
          label: "放大",
          accelerator: "CmdOrCtrl+=",
          click: () => {
            if (!mainWindow) return;
            const next = Math.min(1.5, Number((mainWindow.webContents.getZoomFactor() + 0.1).toFixed(2)));
            mainWindow.webContents.setZoomFactor(next);
            saveConfig({ zoomFactor: next });
          },
        },
        {
          label: "缩小",
          accelerator: "CmdOrCtrl+-",
          click: () => {
            if (!mainWindow) return;
            const next = Math.max(0.75, Number((mainWindow.webContents.getZoomFactor() - 0.1).toFixed(2)));
            mainWindow.webContents.setZoomFactor(next);
            saveConfig({ zoomFactor: next });
          },
        },
        {
          label: "重置缩放",
          accelerator: "CmdOrCtrl+0",
          click: () => {
            if (!mainWindow) return;
            mainWindow.webContents.setZoomFactor(1.0);
            saveConfig({ zoomFactor: 1.0 });
          },
        },
        { type: "separator" },
        { role: "togglefullscreen", label: "全屏" },
        {
          role: "toggleDevTools",
          label: "开发者工具",
          accelerator: IS_MAC ? "Alt+Command+I" : "Ctrl+Shift+I",
        },
      ],
    },
    ...(IS_MAC
      ? [
          {
            label: "窗口",
            submenu: [
              { role: "minimize", label: "最小化" },
              { role: "zoom", label: "缩放" },
              { type: "separator" },
              { role: "front", label: "前置全部窗口" },
            ],
          },
        ]
      : []),
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function persistBounds() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const isMaximized = mainWindow.isMaximized();
  const bounds = isMaximized ? config.windowBounds : mainWindow.getBounds();
  saveConfig({
    windowBounds: {
      width: Math.max(960, bounds.width || 1440),
      height: Math.max(640, bounds.height || 920),
      x: bounds.x,
      y: bounds.y,
      isMaximized,
    },
  });
}

function createMainWindow() {
  const b = config.windowBounds || {};
  mainWindow = new BrowserWindow({
    width: b.width || 1440,
    height: b.height || 920,
    x: typeof b.x === "number" ? b.x : undefined,
    y: typeof b.y === "number" ? b.y : undefined,
    minWidth: 960,
    minHeight: 640,
    show: false,
    title: "PaperFlow",
    autoHideMenuBar: !IS_MAC,
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#161618" : "#F5F5F7",
    icon: IS_MAC ? undefined : getAppIconPath(256),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
    },
  });

  if (b.isMaximized) {
    mainWindow.maximize();
  }

  mainWindow.once("ready-to-show", () => {
    if (!SMOKE_TEST) {
      mainWindow.show();
    }
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url && !isInternalAppUrl(url)) {
      shell.openExternal(url);
      return { action: "deny" };
    }
    return { action: "allow" };
  });

  mainWindow.webContents.on("will-navigate", (event, url) => {
    if (!isInternalAppUrl(url)) {
      event.preventDefault();
      shell.openExternal(url);
    }
  });

  mainWindow.webContents.on("did-fail-load", (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (!isMainFrame) return;
    if (errorCode === -3) return; // ERR_ABORTED
    if (String(validatedURL || "").startsWith("file://")) return;
    loadStatusScreen({ mode: "error", reason: `${errorDescription} (${errorCode})` });
  });

  let saveTimer = null;
  const scheduleBoundsSave = () => {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(persistBounds, 400);
  };
  mainWindow.on("resize", scheduleBoundsSave);
  mainWindow.on("move", scheduleBoundsSave);
  mainWindow.on("maximize", scheduleBoundsSave);
  mainWindow.on("unmaximize", scheduleBoundsSave);

  mainWindow.on("show", () => refreshTrayMenu());
  mainWindow.on("hide", () => refreshTrayMenu());

  mainWindow.on("close", (event) => {
    persistBounds();
    if (!isQuitting) {
      if (IS_MAC) {
        event.preventDefault();
        mainWindow.hide();
        return;
      }
      if (config.minimizeToTray && tray) {
        event.preventDefault();
        mainWindow.hide();
        refreshTrayMenu();
      }
    }
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  loadPaperFlowApp().then(async () => {
    if (SMOKE_TEST) {
      const url = mainWindow?.webContents?.getURL() || "";
      const title = mainWindow?.webContents?.getTitle() || "";
      const health = await probeLocalHealth(backendUrl, ipcToken, 4000);
      console.log(
        "PAPERFLOW_DESKTOP_SMOKE_OK",
        JSON.stringify({
          platform: process.platform,
          url,
          title,
          privateSidecar: backendUrl,
          dataDir: getLocalDataDir(),
          health,
        })
      );
      isQuitting = true;
      stopManagedBackend();
      app.quit();
    }
  });
}

function registerIpc() {
  ipcMain.on("pf:get-runtime-config", (event) => {
    event.returnValue = {
      platform: process.platform,
      apiBaseUrl: backendUrl,
      apiToken: ipcToken,
    };
  });

  ipcMain.handle("pf:get-local-status", async () => {
    const probe = backendReady ? { ok: true } : await probeLocalHealth(backendUrl, ipcToken, 900);
    return {
      ready: Boolean(probe.ok),
      starting: backendStarting,
      platform: process.platform,
      repoRoot: resolvedRepoRoot || discoverRepoRoot(),
      dataDir: getLocalDataDir(),
      error: backendError,
      recentLogs: backendLogs.slice(-20),
    };
  });

  ipcMain.handle("pf:restart-backend", async () => {
    await loadPaperFlowApp({ forceFresh: true, forceRestart: true });
    return { ok: backendReady, error: backendError };
  });

  ipcMain.handle("pf:select-repo-root", async () => {
    return await promptSelectRepoRoot();
  });

  ipcMain.handle("pf:open-data-dir", () => {
    openLocalDataDir();
    return { ok: true };
  });

  ipcMain.handle("pf:open-external", (_event, url) => {
    if (url && /^https?:\/\//i.test(url) && !url.startsWith(backendUrl)) {
      shell.openExternal(url);
    }
  });
}

// Ensure clean WM_CLASS matching paperflow.desktop on Ubuntu/GNOME
app.setName("PaperFlow");
if (process.platform === "linux") {
  app.commandLine.appendSwitch("class", "PaperFlow");
}

const gotLock = SMOKE_TEST ? true : app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.show();
      mainWindow.focus();
    } else {
      createMainWindow();
    }
  });

  app.whenReady().then(() => {
    config = loadConfig();
    discoverRepoRoot();
    registerAppProtocol();
    registerIpc();
    buildAppMenu();
    if (!SMOKE_TEST) {
      createTray();
    }
    createMainWindow();
  });

  app.on("activate", () => {
    if (!mainWindow || mainWindow.isDestroyed()) {
      createMainWindow();
    } else {
      mainWindow.show();
      mainWindow.focus();
    }
  });

  app.on("before-quit", () => {
    isQuitting = true;
    persistBounds();
    stopManagedBackend();
  });

  app.on("will-quit", () => {
    stopManagedBackend();
  });

  app.on("window-all-closed", () => {
    if (IS_MAC && !isQuitting) {
      return;
    }
    if (isQuitting || !tray) {
      stopManagedBackend();
      app.quit();
    }
  });
}
