const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("paperflowDesktop", {
  isDesktop: true,
  platform: process.platform,
  getConfig: () => ipcRenderer.invoke("pf:get-config"),
  setServerUrl: (url) => ipcRenderer.invoke("pf:set-server-url", url),
  testServer: (url) => ipcRenderer.invoke("pf:test-server", url),
  retryConnect: () => ipcRenderer.invoke("pf:retry-connect"),
  openExternal: (url) => ipcRenderer.invoke("pf:open-external", url),
  openSettings: () => ipcRenderer.invoke("pf:open-settings"),
  closeSettings: () => ipcRenderer.invoke("pf:close-settings"),
});
