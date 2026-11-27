#!/usr/bin/env node
/**
 * Cross-platform (macOS + Linux Ubuntu) script to build and sync web/dist into desktop/renderer
 * so Electron packages (macOS .dmg/.zip & Ubuntu .AppImage/.deb) carry a self-contained UI bundle.
 */
const { spawnSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const desktopDir = path.resolve(__dirname, "..");
const repoRoot = path.resolve(desktopDir, "..");
const webDir = path.join(repoRoot, "web");
const webDist = path.join(webDir, "dist");
const rendererDir = path.join(desktopDir, "renderer");

const forceBuild = process.argv.includes("--build");
const needsBuild = forceBuild || !fs.existsSync(path.join(webDist, "index.html"));

if (needsBuild) {
  if (!fs.existsSync(path.join(webDir, "node_modules"))) {
    console.log("[prepare_renderer] Installing frontend dependencies...");
    const inst = spawnSync("npm", ["install", "--no-audit", "--no-fund"], {
      cwd: webDir,
      stdio: "inherit",
      shell: process.platform === "win32",
    });
    if (inst.status !== 0) {
      process.exit(inst.status || 1);
    }
  }
  console.log("[prepare_renderer] Building frontend bundle...");
  const build = spawnSync("npm", ["run", "build"], {
    cwd: webDir,
    stdio: "inherit",
    shell: process.platform === "win32",
  });
  if (build.status !== 0) {
    process.exit(build.status || 1);
  }
}

if (!fs.existsSync(path.join(webDist, "index.html"))) {
  console.error(`[prepare_renderer] Missing built frontend at ${webDist}`);
  process.exit(1);
}

fs.rmSync(rendererDir, { recursive: true, force: true });
fs.cpSync(webDist, rendererDir, { recursive: true });
console.log(`[prepare_renderer] Synced ${webDist} -> ${rendererDir}`);
