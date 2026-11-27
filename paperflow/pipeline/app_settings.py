from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

from paperflow.config import Settings
from paperflow.llm.cli_auth import (
    CLI_PROVIDER_SPECS,
    detect_all_clis,
    find_cli_binary,
    probe_cli_auth_status,
)
from paperflow.llm.client import CLI_PROVIDERS, VALID_PROVIDERS, LLMClient
from paperflow.storage.sqlite_repo import SQLiteRepository

logger = logging.getLogger(__name__)

APP_SETTINGS_META_KEY = "paperflow_app_settings_v1"
DEFAULT_RSSHUB_URL = "http://127.0.0.1:1200"
VALID_STORAGE_MODES = ("local", "local_with_gdrive")


def _mask_secret(val: str) -> str:
    """Return a masked preview of a secret string without ever exposing the full token."""
    cleaned = (val or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) >= 12:
        return f"{cleaned[:4]}...{cleaned[-4:]}"
    if len(cleaned) >= 6:
        return f"{cleaned[:2]}...{cleaned[-2:]}"
    return "••••"


def _format_env_value(val: str) -> str:
    """Safely format a single-line .env value."""
    single_line = (val or "").replace("\r", "").replace("\n", "").strip()
    if not single_line:
        return ""
    if any(ch in single_line for ch in (" ", "\t", "#", '"', "'")):
        escaped = single_line.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return single_line


def _upsert_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Safely update or append keys in an .env file while preserving comments and enforcing chmod 600."""
    if not updates:
        return
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue

        matched_key = None
        for key in list(remaining.keys()):
            if re.match(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=", line):
                matched_key = key
                break
        if matched_key is not None:
            val = remaining.pop(matched_key)
            new_lines.append(f"{matched_key}={_format_env_value(val)}")
        else:
            new_lines.append(line)

    for key, val in remaining.items():
        new_lines.append(f"{key}={_format_env_value(val)}")

    content = "\n".join(new_lines).rstrip("\n") + "\n"
    env_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError as exc:
        logger.debug("Could not chmod 600 on %s: %s", env_path, exc)


def _read_env_file_value(env_path: Path, key: str) -> str:
    """Read a single key from an .env file (strips quotes, ignores comments)."""
    if not env_path.is_file():
        return ""
    pattern = re.compile(rf"^\s*(?:export\s+)?{re.escape(key)}\s*=\s*(.*)$")
    try:
        for line in env_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            m = pattern.match(line)
            if m:
                raw = m.group(1).strip()
                if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
                    raw = raw[1:-1]
                return raw.strip()
    except OSError:
        return ""
    return ""


def _update_config_yaml_social_enabled(config_path: Path, x_enabled: bool) -> bool:
    """Persist watchlist.social_enabled into config.yaml cleanly."""
    if not config_path.is_file():
        return False
    try:
        raw: dict[str, Any] = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            return False
        wl = raw.setdefault("watchlist", {})
        if not isinstance(wl, dict):
            wl = {}
            raw["watchlist"] = wl
        wl["social_enabled"] = bool(x_enabled)
        config_path.write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return True
    except Exception as exc:
        logger.warning("Failed updating watchlist.social_enabled in %s: %s", config_path, exc)
        return False


def _probe_binary(candidates: list[str]) -> str:
    for cand in candidates:
        raw = (cand or "").strip()
        if not raw:
            continue
        p = Path(raw).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(raw)
        if found:
            return found
    return ""


class AppSettingsManager:
    """Manages runtime non-secret settings (SQLite meta_kv), local .env secrets (0600), and RSSHub/X setup."""

    def __init__(self, settings: Settings, repo: SQLiteRepository) -> None:
        self.settings = settings
        self.repo = repo
        self.env_path = settings.root_dir / ".env"
        self.rsshub_dir = settings.root_dir / "deploy" / "rsshub"
        self.rsshub_env_path = self.rsshub_dir / ".env"

    def _load_raw_stored(self) -> dict[str, Any]:
        raw_str = self.repo.get_meta(APP_SETTINGS_META_KEY, "")
        if not raw_str:
            return {}
        try:
            data = json.loads(raw_str)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_raw_stored(self, data: dict[str, Any]) -> None:
        self.repo.set_meta(APP_SETTINGS_META_KEY, json.dumps(data, ensure_ascii=False))

    def load_effective(self) -> dict[str, Any]:
        """Load merged settings combining SQLite meta_kv overrides with config.yaml/.env smart defaults."""
        stored = self._load_raw_stored()
        env = self.settings.env

        if "onboarding_completed" in stored:
            onboarding_completed = bool(stored["onboarding_completed"])
        else:
            onboarding_completed = int(self.repo.stats().get("total_items", 0)) > 0

        pet_enabled = bool(stored.get("pet_enabled", True))
        if "x_enabled" in stored:
            x_enabled = bool(stored["x_enabled"])
        else:
            x_enabled = bool(self.settings.config.watchlist.social_enabled)

        llm_provider = str(stored.get("llm_provider") or env.paperflow_llm_provider or "auto").strip() or "auto"
        tier1_model = str(
            stored["tier1_model"] if "tier1_model" in stored else (env.paperflow_tier1_model or "")
        ).strip()
        tier2_model = str(
            stored["tier2_model"] if "tier2_model" in stored else (env.paperflow_tier2_model or "")
        ).strip()
        deep_model = str(
            stored["deep_model"] if "deep_model" in stored else (env.paperflow_deep_model or "")
        ).strip()
        openai_base_url = str(
            stored["openai_base_url"] if "openai_base_url" in stored else (env.openai_base_url or "")
        ).strip()
        cli_bin = str(stored.get("cli_bin") or "").strip()
        rsshub_base_url = str(
            stored["rsshub_base_url"] if "rsshub_base_url" in stored else (env.rsshub_base_url or "")
        ).strip()

        gdrive_rclone_remote = str(
            stored["gdrive_rclone_remote"]
            if "gdrive_rclone_remote" in stored
            else (env.gdrive_rclone_remote or "")
        ).strip()
        raw_storage_mode = str(stored.get("storage_mode") or "").strip().lower()
        if raw_storage_mode in VALID_STORAGE_MODES:
            storage_mode = raw_storage_mode
        else:
            storage_mode = "local_with_gdrive" if gdrive_rclone_remote else "local"

        return {
            "onboarding_completed": onboarding_completed,
            "pet_enabled": pet_enabled,
            "x_enabled": x_enabled,
            "llm_provider": llm_provider,
            "tier1_model": tier1_model,
            "tier2_model": tier2_model,
            "deep_model": deep_model,
            "openai_base_url": openai_base_url,
            "cli_bin": cli_bin,
            "rsshub_base_url": rsshub_base_url,
            "storage_mode": storage_mode,
            "gdrive_rclone_remote": gdrive_rclone_remote,
        }

    def get_llm_runtime_overrides(self) -> dict[str, Any]:
        """Return persisted LLM overrides suitable for LLMClient.apply_runtime_config()."""
        stored = self._load_raw_stored()
        out: dict[str, Any] = {}
        for key in ("llm_provider", "tier1_model", "tier2_model", "deep_model", "openai_base_url", "cli_bin"):
            if key in stored:
                out[key] = stored[key]
        return out

    def apply_to_runtime(self, llm: LLMClient, social_cfg: Any | None = None) -> None:
        """Synchronize stored runtime settings into live Settings, LLMClient, and SocialBackendConfig."""
        stored = self._load_raw_stored()
        overrides = self.get_llm_runtime_overrides()
        if overrides:
            llm.apply_runtime_config(overrides)

        if "x_enabled" in stored:
            self.settings.config.watchlist.social_enabled = bool(stored["x_enabled"])

        if "rsshub_base_url" in stored:
            url = str(stored["rsshub_base_url"] or "").strip().rstrip("/")
            self.settings.env.rsshub_base_url = url
            if social_cfg is not None:
                social_cfg.rsshub_base_url = url

        eff = self.load_effective()
        if eff["storage_mode"] == "local_with_gdrive":
            self.settings.env.gdrive_rclone_remote = eff["gdrive_rclone_remote"]
        elif "storage_mode" in stored:
            self.settings.env.gdrive_rclone_remote = ""

    def is_rsshub_token_configured(self) -> bool:
        return bool(_read_env_file_value(self.rsshub_env_path, "TWITTER_AUTH_TOKEN"))

    @staticmethod
    def _probe_rsshub(base_url: str, timeout: float = 1.5) -> bool:
        clean = (base_url or "").strip().rstrip("/")
        if not clean:
            return False
        try:
            resp = httpx.get(f"{clean}/healthz", timeout=timeout, follow_redirects=True)
            return resp.status_code < 400
        except Exception:
            return False

    def detect_environment(self) -> dict[str, Any]:
        """Probe locally installed AI CLIs (including login status), Docker, rclone, and local RSSHub connectivity."""
        env = self.settings.env
        clis = detect_all_clis(env, probe_auth=True)

        eff = self.load_effective()
        rsshub_url = (eff["rsshub_base_url"] or env.rsshub_base_url or DEFAULT_RSSHUB_URL).strip().rstrip("/")
        docker_installed = shutil.which("docker") is not None
        rclone_installed = shutil.which("rclone") is not None
        token_configured = self.is_rsshub_token_configured()
        reachable = self._probe_rsshub(rsshub_url, timeout=1.5)

        return {
            "clis": clis,
            "docker_installed": docker_installed,
            "rclone_installed": rclone_installed,
            "rsshub_reachable": reachable,
            "rsshub_token_configured": token_configured,
            "rsshub_base_url": rsshub_url,
        }

    def get_health_summary(self, llm: LLMClient) -> dict[str, Any]:
        """Compact summary embedded under health.app_settings."""
        _ = llm
        eff = self.load_effective()
        rsshub_url = (eff["rsshub_base_url"] or self.settings.env.rsshub_base_url).strip()
        gdrive_configured = bool(eff["storage_mode"] == "local_with_gdrive" and eff["gdrive_rclone_remote"])
        return {
            "onboarding_completed": bool(eff["onboarding_completed"]),
            "pet_enabled": bool(eff["pet_enabled"]),
            "x_enabled": bool(eff["x_enabled"]),
            "rsshub_configured": bool(rsshub_url),
            "x_api_configured": bool(self.settings.env.x_bearer_token.strip()),
            "storage_mode": str(eff["storage_mode"]),
            "gdrive_configured": gdrive_configured,
        }

    def get_app_settings(self, llm: LLMClient) -> dict[str, Any]:
        """Full UI-safe readout for GET /api/settings/app (secrets are masked only)."""
        eff = self.load_effective()
        info = llm.provider_info()
        env = self.settings.env
        gdrive_configured = bool(eff["storage_mode"] == "local_with_gdrive" and eff["gdrive_rclone_remote"])
        return {
            "onboarding_completed": bool(eff["onboarding_completed"]),
            "pet_enabled": bool(eff["pet_enabled"]),
            "x_enabled": bool(eff["x_enabled"]),
            "llm": {
                "requested_provider": eff["llm_provider"],
                "active_provider": info["provider"],
                "display_name": info["display_name"],
                "short_label": info["short_label"],
                "heavy_label": info["heavy_label"],
                "tier1_model": info["tier1_model"],
                "tier2_model": info["tier2_model"],
                "deep_model": info["deep_model"],
                "openai_base_url": eff["openai_base_url"] or env.openai_base_url.strip(),
                "cli_bin": eff["cli_bin"],
                "has_openai_key": bool(env.openai_api_key.strip()),
                "has_anthropic_key": bool(env.anthropic_api_key.strip()),
                "has_gemini_key": bool(env.gemini_api_key.strip()),
                "masked_keys": {
                    "openai": _mask_secret(env.openai_api_key),
                    "anthropic": _mask_secret(env.anthropic_api_key),
                    "gemini": _mask_secret(env.gemini_api_key),
                },
                "configured": info["configured"],
                "auth_mode": info["auth_mode"],
            },
            "x": {
                "enabled": bool(eff["x_enabled"]),
                "rsshub_base_url": eff["rsshub_base_url"] or env.rsshub_base_url.strip(),
                "has_x_bearer_token": bool(env.x_bearer_token.strip()),
                "rsshub_token_configured": self.is_rsshub_token_configured(),
            },
            "storage": {
                "mode": str(eff["storage_mode"]),
                "data_dir": str(self.settings.data_dir),
                "sqlite_path": str(self.settings.sqlite_path),
                "lancedb_dir": str(self.settings.lancedb_dir),
                "archive_dir": str(self.settings.archive_dir),
                "gdrive_rclone_remote": str(eff["gdrive_rclone_remote"]),
                "gdrive_configured": gdrive_configured,
            },
        }

    def save_llm_settings(self, llm: LLMClient, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist LLM provider/model settings to SQLite + .env (chmod 600) and apply live."""
        provider = str(payload.get("provider") or "").strip().lower()
        if provider not in VALID_PROVIDERS:
            raise ValueError(f"Unsupported LLM provider: {provider!r}")

        stored = self._load_raw_stored()
        prev_provider = str(stored.get("llm_provider") or self.settings.env.paperflow_llm_provider or "auto").strip().lower()
        provider_changed = prev_provider != provider

        api_key = str(payload.get("api_key") or "").strip()
        req_base_url = str(payload.get("base_url") or "").strip() if payload.get("base_url") is not None else None
        req_cli_bin = str(payload.get("cli_bin") or "").strip() if payload.get("cli_bin") is not None else None

        # Pre-flight validation so users never silently fall back to "未配置 AI"
        resolved_cli_path = ""
        if provider in CLI_PROVIDERS:
            explicit_bin = req_cli_bin if req_cli_bin is not None else ("" if provider_changed else str(stored.get("cli_bin") or "").strip())
            found = find_cli_binary(provider, explicit_bin=explicit_bin, settings_env=self.settings.env)
            if not found:
                disp = CLI_PROVIDER_SPECS.get(provider, {}).get("display_name", provider)
                raise ValueError(
                    f"本机尚未检测到 {disp}，请先点击「自动安装并登录」或在高级参数中指定 CLI 路径。"
                )
            resolved_cli_path = found
        elif provider == "openai_api":
            if not (api_key or self.settings.env.openai_api_key.strip()):
                raise ValueError("请先填写 OpenAI API Key。")
        elif provider == "anthropic_api":
            if not (api_key or self.settings.env.anthropic_api_key.strip()):
                raise ValueError("请先填写 Anthropic API Key。")
        elif provider == "gemini_api":
            if not (api_key or self.settings.env.gemini_api_key.strip()):
                raise ValueError("请先填写 Gemini API Key。")
        elif provider == "openai_compatible":
            eff_base = req_base_url if req_base_url is not None else (
                str(stored.get("openai_base_url") or self.settings.env.openai_base_url or "").strip()
            )
            if not eff_base:
                raise ValueError("请先填写 OpenAI 兼容接口的 Base URL（如 http://127.0.0.1:11434/v1）。")

        stored["llm_provider"] = provider

        env_updates: dict[str, str] = {"PAPERFLOW_LLM_PROVIDER": provider}
        self.settings.env.paperflow_llm_provider = provider

        if api_key:
            if provider == "gemini_api" or (provider == "auto" and api_key.startswith("AIza")):
                env_updates["GEMINI_API_KEY"] = api_key
                self.settings.env.gemini_api_key = api_key
            elif provider == "anthropic_api" or (provider == "auto" and api_key.startswith("sk-ant-")):
                env_updates["ANTHROPIC_API_KEY"] = api_key
                self.settings.env.anthropic_api_key = api_key
            elif provider in ("openai_api", "openai_compatible") or (provider == "auto" and api_key.startswith("sk-")):
                env_updates["OPENAI_API_KEY"] = api_key
                self.settings.env.openai_api_key = api_key

        if req_base_url is not None:
            stored["openai_base_url"] = req_base_url
            self.settings.env.openai_base_url = req_base_url
            if req_base_url or provider in ("openai_api", "openai_compatible"):
                env_updates["OPENAI_BASE_URL"] = req_base_url
        elif provider_changed and provider == "openai_api":
            # Prevent a stale Ollama/DeepSeek base URL from hijacking official OpenAI API
            stored["openai_base_url"] = ""
            self.settings.env.openai_base_url = ""
            env_updates["OPENAI_BASE_URL"] = ""

        if req_cli_bin is not None:
            clean_bin = req_cli_bin
            stored["cli_bin"] = clean_bin
            if clean_bin and provider in CLI_PROVIDERS:
                if provider == "claude_code":
                    self.settings.env.claude_bin = clean_bin
                    env_updates["CLAUDE_BIN"] = clean_bin
                elif provider == "codex_cli":
                    self.settings.env.codex_bin = clean_bin
                    env_updates["CODEX_BIN"] = clean_bin
                elif provider == "gemini_cli":
                    self.settings.env.gemini_cli_bin = clean_bin
                    env_updates["GEMINI_CLI_BIN"] = clean_bin
                elif provider == "agy_cli":
                    self.settings.env.agy_bin = clean_bin
                    env_updates["AGY_BIN"] = clean_bin
        elif provider_changed:
            stored["cli_bin"] = ""

        if payload.get("tier1_model") is not None:
            t1 = str(payload.get("tier1_model") or "").strip()
            stored["tier1_model"] = t1
            self.settings.env.paperflow_tier1_model = t1
            env_updates["PAPERFLOW_TIER1_MODEL"] = t1
        elif provider_changed:
            stored["tier1_model"] = ""
            self.settings.env.paperflow_tier1_model = ""
            env_updates["PAPERFLOW_TIER1_MODEL"] = ""

        if payload.get("tier2_model") is not None:
            t2 = str(payload.get("tier2_model") or "").strip()
            stored["tier2_model"] = t2
            self.settings.env.paperflow_tier2_model = t2
            env_updates["PAPERFLOW_TIER2_MODEL"] = t2
        elif provider_changed:
            stored["tier2_model"] = ""
            self.settings.env.paperflow_tier2_model = ""
            env_updates["PAPERFLOW_TIER2_MODEL"] = ""

        if payload.get("deep_model") is not None:
            deep = str(payload.get("deep_model") or "").strip()
            stored["deep_model"] = deep
            self.settings.env.paperflow_deep_model = deep
            env_updates["PAPERFLOW_DEEP_MODEL"] = deep
        elif provider_changed:
            stored["deep_model"] = ""
            self.settings.env.paperflow_deep_model = ""
            env_updates["PAPERFLOW_DEEP_MODEL"] = ""

        self._save_raw_stored(stored)
        _upsert_env_file(self.env_path, env_updates)
        llm.apply_runtime_config(self.get_llm_runtime_overrides())

        result: dict[str, Any] = {
            "ok": True,
            "llm": llm.provider_info(),
        }
        if provider in CLI_PROVIDERS and resolved_cli_path:
            result["auth"] = probe_cli_auth_status(provider, resolved_cli_path)
        return result

    def test_llm_settings(
        self,
        llm: LLMClient,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Test either the currently active LLM or a temporary candidate configuration without mutating state."""
        clean_payload = {k: v for k, v in (payload or {}).items() if v is not None}
        if not clean_payload:
            return llm.test_connection()

        temp_overrides = self.get_llm_runtime_overrides()
        prev_provider = str(
            temp_overrides.get("llm_provider") or self.settings.env.paperflow_llm_provider or "auto"
        ).strip().lower()
        provider = str(clean_payload.get("provider") or "").strip().lower()
        if provider:
            if provider not in VALID_PROVIDERS:
                return {
                    "ok": False,
                    "provider": provider,
                    "display_name": provider,
                    "latency_ms": 0,
                    "reply": "",
                    "error": f"Unsupported LLM provider: {provider}",
                }
            temp_overrides["llm_provider"] = provider
            if provider != prev_provider:
                temp_overrides["tier1_model"] = ""
                temp_overrides["tier2_model"] = ""
                temp_overrides["deep_model"] = ""
                temp_overrides["cli_bin"] = ""
                if provider == "openai_api" and "base_url" not in clean_payload:
                    temp_overrides["openai_base_url"] = ""

        if "base_url" in clean_payload:
            temp_overrides["openai_base_url"] = str(clean_payload["base_url"]).strip()
        if "cli_bin" in clean_payload:
            temp_overrides["cli_bin"] = str(clean_payload["cli_bin"]).strip()
        if "tier1_model" in clean_payload:
            temp_overrides["tier1_model"] = str(clean_payload["tier1_model"]).strip()
        if "tier2_model" in clean_payload:
            temp_overrides["tier2_model"] = str(clean_payload["tier2_model"]).strip()
        if "deep_model" in clean_payload:
            temp_overrides["deep_model"] = str(clean_payload["deep_model"]).strip()

        api_key = str(clean_payload.get("api_key") or "").strip()
        target_provider = provider or str(temp_overrides.get("llm_provider") or self.settings.env.paperflow_llm_provider)
        if api_key:
            if target_provider == "gemini_api":
                temp_overrides["gemini_api_key"] = api_key
            elif target_provider == "anthropic_api":
                temp_overrides["anthropic_api_key"] = api_key
            elif target_provider in ("openai_api", "openai_compatible"):
                temp_overrides["openai_api_key"] = api_key

        if target_provider in CLI_PROVIDERS:
            cli_path = find_cli_binary(
                target_provider,
                explicit_bin=str(temp_overrides.get("cli_bin") or ""),
                settings_env=self.settings.env,
            )
            disp = str(CLI_PROVIDER_SPECS.get(target_provider, {}).get("display_name") or target_provider)
            if not cli_path:
                return {
                    "ok": False,
                    "provider": target_provider,
                    "display_name": disp,
                    "latency_ms": 0,
                    "reply": "",
                    "error": f"本机尚未检测到 {disp}，请点击一键安装或指定 CLI 路径。",
                    "need_install": True,
                    "need_auth": False,
                }
            probe = probe_cli_auth_status(target_provider, cli_path)
            if probe.get("logged_in") is False:
                return {
                    "ok": False,
                    "provider": target_provider,
                    "display_name": disp,
                    "latency_ms": 0,
                    "reply": "",
                    "error": f"{disp} 尚未登录，请点击「立即验证登录」自动打开验证页面。",
                    "need_install": False,
                    "need_auth": True,
                }

        temp_client = LLMClient(self.settings, runtime_overrides=temp_overrides)
        return temp_client.test_connection()

    def save_preferences(
        self,
        llm: LLMClient,
        payload: dict[str, Any],
        social_cfg: Any | None = None,
    ) -> dict[str, Any]:
        """Update UI & pipeline preferences (pet_enabled, x_enabled, onboarding_completed)."""
        _ = social_cfg
        stored = self._load_raw_stored()

        if payload.get("pet_enabled") is not None:
            stored["pet_enabled"] = bool(payload["pet_enabled"])

        if payload.get("x_enabled") is not None:
            new_x = bool(payload["x_enabled"])
            stored["x_enabled"] = new_x
            self.settings.config.watchlist.social_enabled = new_x
            _update_config_yaml_social_enabled(self.settings.config_path, new_x)

        if payload.get("onboarding_completed") is not None:
            stored["onboarding_completed"] = bool(payload["onboarding_completed"])

        self._save_raw_stored(stored)
        return {
            "ok": True,
            "app_settings": self.get_health_summary(llm),
        }

    def save_storage_settings(
        self,
        llm: LLMClient,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Choose between local-only storage (default) and local storage + optional Google Drive backup (rclone)."""
        mode = str(payload.get("mode") or "").strip().lower()
        if mode not in VALID_STORAGE_MODES:
            raise ValueError(f"Unsupported storage mode: {mode!r} (expected 'local' or 'local_with_gdrive')")

        stored = self._load_raw_stored()
        stored["storage_mode"] = mode

        if mode == "local":
            if payload.get("gdrive_rclone_remote") is not None:
                stored["gdrive_rclone_remote"] = str(payload.get("gdrive_rclone_remote") or "").strip()
            self.settings.env.gdrive_rclone_remote = ""
            if self.env_path.is_file() and _read_env_file_value(self.env_path, "GDRIVE_RCLONE_REMOTE"):
                _upsert_env_file(self.env_path, {"GDRIVE_RCLONE_REMOTE": ""})
        else:
            raw_remote = (
                str(payload.get("gdrive_rclone_remote") or "").strip()
                if payload.get("gdrive_rclone_remote") is not None
                else str(stored.get("gdrive_rclone_remote") or self.settings.env.gdrive_rclone_remote or "").strip()
            )
            if not raw_remote:
                raise ValueError("启用 Google Drive 备份时请填写 rclone 远端路径（如 gdrive:PaperFlow）")
            if ":" not in raw_remote:
                raise ValueError("rclone 远端格式应为 <remote>:<path>（例如 gdrive:PaperFlow）")
            stored["gdrive_rclone_remote"] = raw_remote
            self.settings.env.gdrive_rclone_remote = raw_remote
            _upsert_env_file(self.env_path, {"GDRIVE_RCLONE_REMOTE": raw_remote})

        self._save_raw_stored(stored)
        return {
            "ok": True,
            "storage": self.get_app_settings(llm)["storage"],
            "app_settings": self.get_health_summary(llm),
        }

    def complete_onboarding(
        self,
        llm: LLMClient,
        payload: dict[str, Any] | None = None,
        social_cfg: Any | None = None,
    ) -> dict[str, Any]:
        merged = dict(payload or {})
        merged["onboarding_completed"] = True
        return self.save_preferences(llm, merged, social_cfg=social_cfg)

    def configure_rsshub(
        self,
        llm: LLMClient,
        payload: dict[str, Any],
        social_cfg: Any | None = None,
    ) -> dict[str, Any]:
        """Configure local RSSHub / X API credentials securely (chmod 600) and optionally start Docker RSSHub."""
        _ = llm
        stored = self._load_raw_stored()
        eff = self.load_effective()

        auth_token = str(payload.get("auth_token") or "").strip()
        proxy_uri = str(payload.get("proxy_uri") or "").strip()
        x_bearer_token = str(payload.get("x_bearer_token") or "").strip()
        start_docker = bool(payload.get("start_docker", False))

        # 1) Write RSSHub .env secrets if provided
        rsshub_env_updates: dict[str, str] = {}
        if auth_token:
            rsshub_env_updates["TWITTER_AUTH_TOKEN"] = auth_token
        if "proxy_uri" in payload and payload.get("proxy_uri") is not None:
            if proxy_uri:
                rsshub_env_updates["PROXY_URI"] = proxy_uri
        if rsshub_env_updates:
            _upsert_env_file(self.rsshub_env_path, rsshub_env_updates)

        # 2) Resolve RSSHub base URL
        if "rsshub_base_url" in payload and payload.get("rsshub_base_url") is not None:
            effective_rsshub_url = str(payload.get("rsshub_base_url") or "").strip().rstrip("/")
        elif auth_token or start_docker:
            effective_rsshub_url = (
                eff["rsshub_base_url"] or self.settings.env.rsshub_base_url or DEFAULT_RSSHUB_URL
            ).strip().rstrip("/")
        else:
            effective_rsshub_url = (eff["rsshub_base_url"] or self.settings.env.rsshub_base_url).strip().rstrip("/")

        # 3) Write root .env updates for RSSHUB_BASE_URL / X_BEARER_TOKEN
        root_env_updates: dict[str, str] = {}
        if (
            ("rsshub_base_url" in payload and payload.get("rsshub_base_url") is not None)
            or auth_token
            or start_docker
        ):
            root_env_updates["RSSHUB_BASE_URL"] = effective_rsshub_url
            stored["rsshub_base_url"] = effective_rsshub_url
            self.settings.env.rsshub_base_url = effective_rsshub_url
            if social_cfg is not None:
                social_cfg.rsshub_base_url = effective_rsshub_url

        if x_bearer_token:
            root_env_updates["X_BEARER_TOKEN"] = x_bearer_token
            self.settings.env.x_bearer_token = x_bearer_token
            if social_cfg is not None:
                social_cfg.x_bearer_token = x_bearer_token

        if root_env_updates:
            _upsert_env_file(self.env_path, root_env_updates)

        # 4) Update x_enabled preference & config.yaml
        if payload.get("x_enabled") is not None:
            new_x_enabled = bool(payload["x_enabled"])
        elif auth_token or x_bearer_token or start_docker or effective_rsshub_url:
            new_x_enabled = True
        else:
            new_x_enabled = bool(eff["x_enabled"])

        stored["x_enabled"] = new_x_enabled
        self.settings.config.watchlist.social_enabled = new_x_enabled
        _update_config_yaml_social_enabled(self.settings.config_path, new_x_enabled)
        self._save_raw_stored(stored)

        token_configured = self.is_rsshub_token_configured()
        docker_output = ""
        ok = True
        message = "X / RSSHub 配置已保存。"

        # 5) Optionally start / recreate local Docker RSSHub container
        if start_docker:
            compose_file = self.rsshub_dir / "docker-compose.yml"
            if shutil.which("docker") is None:
                ok = False
                message = (
                    "已保存 RSSHub 配置，但本机未检测到 Docker。"
                    "请先安装 Docker 后进入 deploy/rsshub 目录执行 `docker compose up -d --force-recreate rsshub`。"
                )
            elif not compose_file.is_file():
                ok = False
                message = (
                    "已保存 RSSHub 配置，但未找到 deploy/rsshub/docker-compose.yml。"
                    "请确认仓库完整性或检查本机 RSSHub 地址。"
                )
            else:
                try:
                    proc = subprocess.run(
                        ["docker", "compose", "up", "-d", "--force-recreate", "rsshub"],
                        cwd=str(self.rsshub_dir),
                        capture_output=True,
                        text=True,
                        timeout=45,
                    )
                    combined = "\n".join(
                        part.strip() for part in (proc.stdout, proc.stderr) if part and part.strip()
                    )
                    if auth_token:
                        combined = combined.replace(auth_token, "***")
                    docker_output = combined[:1200]
                    if proc.returncode != 0:
                        ok = False
                        message = (
                            f"已保存配置，但 Docker 启动 RSSHub 失败（退出码 {proc.returncode}）。"
                            "请检查 Docker 服务是否已启动以及当前用户是否有权限访问 Docker。"
                        )
                    else:
                        message = "已保存配置并启动本地 RSSHub 容器。"
                except subprocess.TimeoutExpired:
                    ok = False
                    message = (
                        "已保存配置，但 Docker 启动 RSSHub 超时（可能正在首次拉取镜像）。"
                        "请稍后点击检测或在终端执行 `docker compose -f deploy/rsshub/docker-compose.yml ps` 查看状态。"
                    )
                except Exception as exc:
                    ok = False
                    message = f"已保存配置，但调用 Docker 时发生错误：{str(exc)[:240]}"

        # 6) Probe RSSHub reachability (brief retry right after docker start)
        reachable = False
        if effective_rsshub_url:
            if start_docker and ok:
                for attempt in range(4):
                    if self._probe_rsshub(effective_rsshub_url, timeout=1.5):
                        reachable = True
                        break
                    if attempt < 3:
                        time.sleep(1.0)
                if reachable:
                    message = "RSSHub 容器已启动并就绪，X 推文同步已开启。"
                else:
                    message = "RSSHub 容器已启动，服务仍在初始化中，请稍等几秒后再次检测。"
            else:
                reachable = self._probe_rsshub(effective_rsshub_url, timeout=1.5)
                if ok and new_x_enabled and reachable:
                    message = "X / RSSHub 配置已保存且服务可访问。"
                elif ok and not new_x_enabled:
                    message = "已关闭 X 推文同步。"

        return {
            "ok": ok,
            "rsshub_reachable": reachable,
            "rsshub_token_configured": token_configured,
            "x_enabled": new_x_enabled,
            "message": message,
            "docker_output": docker_output,
        }
