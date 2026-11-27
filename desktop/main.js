const {
  app,
  BrowserWindow,
  Menu,
  Tray,
  ipcMain,
  nativeImage,
  nativeTheme,
  Notification,
  shell,
} = require("electron");
const fs = require("fs");
const path = require("path");

const DEFAULT_SERVER_URL = (
  process.env.PAPERFLOW_SERVER_URL || "http://127.0.0.1:8765"
).replace(/\/+$/, "");

const SMOKE_TEST = process.argv.includes("--smoke-test");

let mainWindow = null;
let settingsWindow = null;
let tray = null;
let isQuitting = false;
let config = null;

function configPath() {
  return path.join(app.getPath("userData"), "config.json");
}

function normalizeServerUrl(raw) {
  let value = String(raw || "").trim();
  if (!value) return DEFAULT_SERVER_URL;
  if (!/^https?:\/\//i.test(value)) {
    value = "http://" + value;
  }
  const parsed = new URL(value);
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("仅支持 http:// 或 https:// 地址");
  }
  return parsed.origin + parsed.pathname.replace(/\/+$/, "");
}

function loadConfig() {
  const fallback = {
    serverUrl: DEFAULT_SERVER_URL,
    minimizeToTray: true,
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
      ...parsed,
      serverUrl: process.env.PAPERFLOW_SERVER_URL
        ? normalizeServerUrl(process.env.PAPERFLOW_SERVER_URL)
        : normalizeServerUrl(parsed.serverUrl || DEFAULT_SERVER_URL),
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
  try {
    fs.mkdirSync(path.dirname(configPath()), { recursive: true });
    fs.writeFileSync(configPath(), JSON.stringify(config, null, 2), "utf8");
  } catch (err) {
    console.error("Failed to save config:", err);
  }
}

function getAppIconPath(size = 256) {
  const candidate = path.join(__dirname, "assets", "icons", `${size}x${size}.png`);
  if (fs.existsSync(candidate)) return candidate;
  const fallback = path.join(__dirname, "assets", "icons", "512x512.png");
  return fs.existsSync(fallback) ? fallback : undefined;
}

function isSameServerOrigin(targetUrl) {
  try {
    const a = new URL(targetUrl);
    const b = new URL(config.serverUrl);
    return a.origin === b.origin;
  } catch {
    return false;
  }
}

async function probeServerHealth(url, timeoutMs = 4500) {
  const base = normalizeServerUrl(url);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const started = Date.now();
  try {
    const res = await fetch(`${base}/api/health`, {
      method: "GET",
      signal: controller.signal,
      headers: { Accept: "application/json" },
    });
    const latencyMs = Date.now() - started;
    if (!res.ok) {
      return { ok: false, status: res.status, latencyMs, error: `HTTP ${res.status}` };
    }
    let data = {};
    try {
      data = await res.json();
    } catch {}
    return {
      ok: true,
      status: res.status,
      latencyMs,
      totalItems: data?.stats?.total_items ?? null,
      rsshubConfigured: Boolean(data?.watchlist?.rsshub_configured),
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

async function triggerSyncFromTray() {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const res = await fetch(`${config.serverUrl}/api/ingest/run?sync=false`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
      signal: controller.signal,
    });
    if (res.ok) {
      showNotification("PaperFlow", "已触发论文与资讯源同步，稍后界面将自动刷新。");
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.reload();
      }
    } else {
      showNotification("PaperFlow 同步失败", `服务器返回 HTTP ${res.status}`);
    }
  } catch (err) {
    showNotification(
      "PaperFlow 无法连接服务器",
      `请检查 ${config.serverUrl} 是否在线 (${err?.message || "网络错误"})`
    );
  } finally {
    clearTimeout(timer);
  }
}

function loadOfflineScreen(reason = "") {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const offlinePath = path.join(__dirname, "offline.html");
  mainWindow.loadFile(offlinePath, {
    query: {
      url: config.serverUrl,
      error: reason || "无法连接到 PaperFlow 后端服务",
    },
  });
}

async function loadPaperFlowApp(forceFresh = false) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const health = await probeServerHealth(config.serverUrl, 3500);
  if (!health.ok) {
    loadOfflineScreen(health.error || "服务器暂不可达");
    return;
  }
  try {
    await mainWindow.webContents.session.clearCache().catch(() => {});
    const currentUrl = mainWindow.webContents.getURL() || "";
    if (forceFresh && currentUrl && !currentUrl.startsWith("file://") && isSameServerOrigin(currentUrl)) {
      mainWindow.webContents.reloadIgnoringCache();
    } else {
      await mainWindow.loadURL(config.serverUrl);
    }
    if (config.zoomFactor && config.zoomFactor !== 1.0) {
      mainWindow.webContents.setZoomFactor(config.zoomFactor);
    }
  } catch (err) {
    loadOfflineScreen(err?.message || "加载页面失败");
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

function openSettingsDialog() {
  if (settingsWindow && !settingsWindow.isDestroyed()) {
    settingsWindow.show();
    settingsWindow.focus();
    return;
  }
  settingsWindow = new BrowserWindow({
    width: 480,
    height: 360,
    resizable: false,
    minimizable: false,
    maximizable: false,
    title: "PaperFlow 服务器设置",
    parent: mainWindow && !mainWindow.isDestroyed() ? mainWindow : undefined,
    modal: false,
    autoHideMenuBar: true,
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#1C1C1E" : "#F5F5F7",
    icon: getAppIconPath(128),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  settingsWindow.setMenuBarVisibility(false);
  settingsWindow.loadFile(path.join(__dirname, "settings.html"));
  settingsWindow.on("closed", () => {
    settingsWindow = null;
  });
}

function refreshTrayMenu() {
  if (!tray) return;
  const isVisible = Boolean(mainWindow && !mainWindow.isDestroyed() && mainWindow.isVisible());
  const shortHost = config.serverUrl.replace(/^https?:\/\//, "");
  const menu = Menu.buildFromTemplate([
    {
      label: isVisible ? "隐藏到托盘" : "显示 PaperFlow",
      click: () => toggleMainWindow(),
    },
    { type: "separator" },
    {
      label: "立即同步论文源",
      click: () => triggerSyncFromTray(),
    },
    {
      label: "重新加载界面",
      click: () => loadPaperFlowApp(true),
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
    {
      label: `服务器设置 (${shortHost})...`,
      click: () => openSettingsDialog(),
    },
    {
      label: "在浏览器中打开",
      click: () => shell.openExternal(config.serverUrl),
    },
    { type: "separator" },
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
  const iconPath = getAppIconPath(32) || getAppIconPath(64);
  if (!iconPath) return;
  try {
    const img = nativeImage.createFromPath(iconPath).resize({ width: 22, height: 22 });
    tray = new Tray(img);
    tray.setToolTip("PaperFlow — Frontier Robotics & AI Research");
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
  const template = [
    {
      label: "PaperFlow",
      submenu: [
        {
          label: "服务器地址设置...",
          accelerator: "CmdOrCtrl+,",
          click: () => openSettingsDialog(),
        },
        {
          label: "立即同步论文源",
          accelerator: "CmdOrCtrl+Shift+S",
          click: () => triggerSyncFromTray(),
        },
        {
          label: "在系统浏览器打开",
          click: () => shell.openExternal(config.serverUrl),
        },
        { type: "separator" },
        {
          label: "退出 PaperFlow",
          accelerator: "CmdOrCtrl+Q",
          click: () => {
            isQuitting = true;
            app.quit();
          },
        },
      ],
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
          click: () => loadPaperFlowApp(true),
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
        { role: "toggleDevTools", label: "开发者工具", accelerator: "CmdOrCtrl+Shift+I" },
      ],
    },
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
    autoHideMenuBar: true,
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#161618" : "#F5F5F7",
    icon: getAppIconPath(256),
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
    if (url && !isSameServerOrigin(url)) {
      shell.openExternal(url);
      return { action: "deny" };
    }
    return { action: "allow" };
  });

  mainWindow.webContents.on("will-navigate", (event, url) => {
    if (url.startsWith("file://")) return;
    if (!isSameServerOrigin(url)) {
      event.preventDefault();
      shell.openExternal(url);
    }
  });

  mainWindow.webContents.on("did-fail-load", (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (!isMainFrame) return;
    if (errorCode === -3) return; // ERR_ABORTED
    if (String(validatedURL || "").startsWith("file://")) return;
    loadOfflineScreen(`${errorDescription} (${errorCode})`);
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
    if (!isQuitting && config.minimizeToTray && tray) {
      event.preventDefault();
      mainWindow.hide();
      refreshTrayMenu();
    }
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  loadPaperFlowApp().then(async () => {
    if (SMOKE_TEST) {
      const url = mainWindow?.webContents?.getURL() || "";
      const title = mainWindow?.webContents?.getTitle() || "";
      const health = await probeServerHealth(config.serverUrl, 4000);
      console.log(
        "PAPERFLOW_DESKTOP_SMOKE_OK",
        JSON.stringify({ url, title, serverUrl: config.serverUrl, health })
      );
      isQuitting = true;
      app.quit();
    }
  });
}

function registerIpc() {
  ipcMain.handle("pf:get-config", () => ({
    serverUrl: config.serverUrl,
    minimizeToTray: config.minimizeToTray,
    defaultServerUrl: DEFAULT_SERVER_URL,
  }));

  ipcMain.handle("pf:test-server", async (_event, url) => {
    try {
      return await probeServerHealth(url, 4500);
    } catch (err) {
      return { ok: false, status: 0, latencyMs: 0, error: String(err?.message || err) };
    }
  });

  ipcMain.handle("pf:set-server-url", async (_event, url) => {
    const normalized = normalizeServerUrl(url);
    saveConfig({ serverUrl: normalized });
    refreshTrayMenu();
    if (mainWindow && !mainWindow.isDestroyed()) {
      await loadPaperFlowApp();
    }
    return { ok: true, serverUrl: normalized };
  });

  ipcMain.handle("pf:retry-connect", async () => {
    await loadPaperFlowApp();
    return { ok: true };
  });

  ipcMain.handle("pf:open-external", (_event, url) => {
    if (url && /^https?:\/\//i.test(url)) {
      shell.openExternal(url);
    }
  });

  ipcMain.handle("pf:open-settings", () => {
    openSettingsDialog();
  });

  ipcMain.handle("pf:close-settings", () => {
    if (settingsWindow && !settingsWindow.isDestroyed()) {
      settingsWindow.close();
    }
  });
}

// Ensure clean WM_CLASS matching paperflow.desktop on GNOME/X11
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
    }
  });

  app.whenReady().then(() => {
    config = loadConfig();
    registerIpc();
    buildAppMenu();
    if (!SMOKE_TEST) {
      createTray();
    }
    createMainWindow();
  });

  app.on("before-quit", () => {
    isQuitting = true;
    persistBounds();
  });

  app.on("window-all-closed", () => {
    if (isQuitting || !tray) {
      app.quit();
    }
  });
}
