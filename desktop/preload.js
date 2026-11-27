const { contextBridge, ipcRenderer } = require("electron");

const runtime = ipcRenderer.sendSync("pf:get-runtime-config") || {};

contextBridge.exposeInMainWorld("paperflowDesktop", {
  isDesktop: true,
  platform: runtime.platform || process.platform,
  apiBaseUrl: runtime.apiBaseUrl || "",
  apiToken: runtime.apiToken || "",
  getLocalStatus: () => ipcRenderer.invoke("pf:get-local-status"),
  restartBackend: () => ipcRenderer.invoke("pf:restart-backend"),
  selectRepoRoot: () => ipcRenderer.invoke("pf:select-repo-root"),
  openDataDir: () => ipcRenderer.invoke("pf:open-data-dir"),
  openExternal: (url) => ipcRenderer.invoke("pf:open-external", url),
});
