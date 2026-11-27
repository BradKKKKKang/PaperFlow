from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from paperflow.config import Settings
from paperflow.llm.cli_auth import (
    CLI_PROVIDER_SPECS,
    build_cli_subprocess_env,
    find_cli_binary,
    probe_cli_auth_status,
    resolve_binary_candidate,
)
from paperflow.models import RawResearchItem, ResearchItem, Tier1Evaluation

logger = logging.getLogger(__name__)

VALID_PROVIDERS: tuple[str, ...] = (
    "auto",
    "codex_cli",
    "claude_code",
    "gemini_cli",
    "agy_cli",
    "openai_api",
    "anthropic_api",
    "gemini_api",
    "openai_compatible",
    "heuristic",
)

CLI_PROVIDERS: frozenset[str] = frozenset({"codex_cli", "claude_code", "gemini_cli", "agy_cli"})
API_PROVIDERS: frozenset[str] = frozenset({"openai_api", "anthropic_api", "gemini_api", "openai_compatible"})


def _extract_json_block(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


def _is_auth_error(msg: str) -> bool:
    low = msg.lower()
    return any(
        tok in low
        for tok in (
            "authentication",
            "unauthenticated",
            "api_key",
            "api key",
            "invalid x-api-key",
            "invalid_api_key",
            "unauthorized",
            "not logged in",
            "please sign in",
            "not signed in",
            "login required",
            "codex login",
            "claude login",
            "claude auth",
            "token expired",
            "401",
        )
    )


class LLMClient:
    """Unified multi-provider LLM router supporting local CLIs, cloud/compatible APIs, and heuristic fallback."""

    def __init__(
        self,
        settings: Settings,
        *,
        profile_provider: Callable[[], tuple[str, str]] | None = None,
        runtime_overrides: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self._profile_provider = profile_provider
        self._runtime_overrides: dict[str, Any] = {}
        self._genai_client = None
        self.provider = "heuristic"
        self.apply_runtime_config(runtime_overrides or {})

    def apply_runtime_config(self, overrides: dict[str, Any] | None = None) -> None:
        """Apply live runtime overrides (provider, models, base URL, CLI binary, keys) without server restart."""
        self._runtime_overrides = dict(overrides or {})
        self.provider = self._resolve_provider()
        self._genai_client = None
        if self.provider == "gemini_api":
            api_key = self._get_gemini_api_key()
            if api_key:
                from google import genai

                self._genai_client = genai.Client(api_key=api_key)

    def set_profile_provider(self, provider: Callable[[], tuple[str, str]] | None) -> None:
        """Attach a live (research_interests, anti_interests) provider (e.g., InterestProfileStore)."""
        self._profile_provider = provider

    def _get_profile_texts(self) -> tuple[str, str]:
        if self._profile_provider is not None:
            try:
                interests, anti = self._profile_provider()
                return (interests or "").strip(), (anti or "").strip()
            except Exception as exc:
                logger.warning("profile_provider failed (%s); falling back to static config profile.", exc)
        return (
            self.settings.config.profile.research_interests.strip(),
            self.settings.config.profile.anti_interests.strip(),
        )

    # --- Runtime & environment credential/path helpers ---

    def _ov(self, key: str) -> str:
        val = self._runtime_overrides.get(key)
        return str(val).strip() if val is not None else ""

    def _requested_provider(self) -> str:
        raw = self._ov("llm_provider") or self._ov("provider") or self.settings.env.paperflow_llm_provider or "auto"
        return raw.lower().strip()

    def _get_gemini_api_key(self) -> str:
        return self._ov("gemini_api_key") or self.settings.env.gemini_api_key.strip()

    def _get_anthropic_api_key(self) -> str:
        return self._ov("anthropic_api_key") or self.settings.env.anthropic_api_key.strip()

    def _get_openai_api_key(self) -> str:
        return self._ov("openai_api_key") or self.settings.env.openai_api_key.strip()

    def _get_openai_base_url(self) -> str:
        return (self._ov("openai_base_url") or self.settings.env.openai_base_url).strip()

    @staticmethod
    def _resolve_binary_candidate(candidate: str) -> str | None:
        return resolve_binary_candidate(candidate)

    def _find_cli_bin(self, provider_id: str) -> str | None:
        requested = self._requested_provider()
        custom_cli_bin = self._ov("cli_bin")
        explicit = custom_cli_bin if (custom_cli_bin and requested == provider_id) else ""
        return find_cli_binary(provider_id, explicit_bin=explicit, settings_env=self.settings.env)

    def _agy_exists(self) -> bool:
        return self._find_cli_bin("agy_cli") is not None

    def _agy_cmd(self) -> str:
        return self._find_cli_bin("agy_cli") or "agy"

    def _provider_available(self, provider_id: str) -> bool:
        if provider_id == "gemini_api":
            return bool(self._get_gemini_api_key())
        if provider_id == "anthropic_api":
            return bool(self._get_anthropic_api_key())
        if provider_id == "openai_api":
            return bool(self._get_openai_api_key())
        if provider_id == "openai_compatible":
            return bool(self._get_openai_base_url())
        if provider_id in CLI_PROVIDERS:
            return self._find_cli_bin(provider_id) is not None
        if provider_id == "heuristic":
            return True
        return False

    def _resolve_provider(self) -> str:
        requested = self._requested_provider()

        if requested and requested != "auto":
            if requested in VALID_PROVIDERS and self._provider_available(requested):
                return requested
            return "heuristic"

        # Auto resolution order:
        # 1. API keys / base URL if configured
        for api_prov in ("gemini_api", "anthropic_api", "openai_api", "openai_compatible"):
            if self._provider_available(api_prov):
                return api_prov

        # 2. Local authenticated CLIs if binary exists
        for cli_prov in ("agy_cli", "claude_code", "codex_cli", "gemini_cli"):
            if self._provider_available(cli_prov):
                return cli_prov

        return "heuristic"

    def _resolve_model(self, tier: str) -> str:
        cfg = self.settings.config.llm
        env = self.settings.env

        ov_t1 = (
            self._ov("tier1_model")
            if "tier1_model" in self._runtime_overrides
            else env.paperflow_tier1_model.strip()
        )
        ov_t2 = (
            self._ov("tier2_model")
            if "tier2_model" in self._runtime_overrides
            else env.paperflow_tier2_model.strip()
        )
        ov_deep = (
            self._ov("deep_model")
            if "deep_model" in self._runtime_overrides
            else env.paperflow_deep_model.strip()
        )

        if self.provider == "agy_cli":
            defaults = {
                "tier1": cfg.agy_tier1_model,
                "tier2": cfg.agy_tier2_model,
                "deep": cfg.deep_reasoning_model,
            }
        elif self.provider == "gemini_api":
            defaults = {
                "tier1": cfg.gemini_api_tier1_model,
                "tier2": cfg.gemini_api_tier2_model,
                "deep": cfg.gemini_api_deep_model,
            }
        elif self.provider == "openai_api":
            defaults = {
                "tier1": cfg.openai_tier1_model,
                "tier2": cfg.openai_tier2_model,
                "deep": cfg.openai_deep_model,
            }
        elif self.provider == "anthropic_api":
            defaults = {
                "tier1": cfg.anthropic_tier1_model,
                "tier2": cfg.anthropic_tier2_model,
                "deep": cfg.anthropic_deep_model,
            }
        elif self.provider == "claude_code":
            defaults = {
                "tier1": cfg.claude_code_model,
                "tier2": cfg.claude_code_model,
                "deep": cfg.claude_code_deep_model,
            }
        elif self.provider == "codex_cli":
            defaults = {
                "tier1": cfg.codex_model,
                "tier2": cfg.codex_model,
                "deep": cfg.codex_model,
            }
        elif self.provider == "gemini_cli":
            defaults = {
                "tier1": cfg.gemini_cli_model,
                "tier2": cfg.gemini_cli_model,
                "deep": cfg.gemini_cli_model,
            }
        elif self.provider == "openai_compatible":
            base_m = ov_t1 or cfg.compatible_model
            defaults = {
                "tier1": base_m,
                "tier2": base_m,
                "deep": base_m,
            }
        else:
            return ""

        if tier == "deep":
            return ov_deep or defaults["deep"]
        if tier == "tier2":
            return ov_t2 or defaults["tier2"]
        return ov_t1 or defaults["tier1"]

    def provider_info(self) -> dict[str, Any]:
        """Return UI-safe metadata describing the currently active AI provider and models."""
        t1 = self._resolve_model("tier1")
        t2 = self._resolve_model("tier2")
        deep = self._resolve_model("deep")

        if self.provider == "claude_code":
            display_name, short_label, heavy_label, auth_mode = (
                "Claude Code",
                "Claude",
                "Opus 深度推理",
                "cli",
            )
        elif self.provider == "codex_cli":
            display_name, short_label, heavy_label, auth_mode = (
                "Codex",
                "Codex",
                "Codex 深度推理",
                "cli",
            )
        elif self.provider == "gemini_cli":
            display_name, short_label, heavy_label, auth_mode = (
                "Gemini CLI",
                "Gemini",
                "Gemini 深度推理",
                "cli",
            )
        elif self.provider == "agy_cli":
            is_g4 = (t2 or t1).lower().startswith("gemini-4")
            display_name = "Gemini 4" if is_g4 else "Antigravity"
            short_label = "Gemini 4" if is_g4 else "AGY"
            heavy_label = "Carbon 深度推理" if "carbon" in deep.lower() else "深度推理"
            auth_mode = "cli"
        elif self.provider == "openai_api":
            display_name, short_label, heavy_label, auth_mode = (
                "OpenAI",
                "GPT",
                "深度推理",
                "api",
            )
        elif self.provider == "anthropic_api":
            display_name, short_label, heavy_label, auth_mode = (
                "Claude",
                "Claude",
                "Opus 深度推理",
                "api",
            )
        elif self.provider == "gemini_api":
            display_name, short_label, heavy_label, auth_mode = (
                "Gemini",
                "Gemini",
                "Gemini Pro 深度推理",
                "api",
            )
        elif self.provider == "openai_compatible":
            display_name, short_label, heavy_label, auth_mode = (
                "OpenAI 兼容模型",
                "AI",
                "深度推理",
                "api",
            )
        else:
            display_name, short_label, heavy_label, auth_mode = (
                "未配置 AI",
                "未配置 AI",
                "深度推理",
                "none",
            )

        return {
            "provider": self.provider,
            "display_name": display_name,
            "short_label": short_label,
            "tier1_model": t1,
            "tier2_model": t2,
            "deep_model": deep,
            "heavy_label": heavy_label,
            "configured": self.provider != "heuristic",
            "auth_mode": auth_mode,
        }

    def test_connection(self) -> dict[str, Any]:
        """Run a minimal connectivity probe against the active provider."""
        info = self.provider_info()
        if self.provider == "heuristic":
            requested = self._requested_provider()
            if requested in CLI_PROVIDERS:
                spec = CLI_PROVIDER_SPECS.get(requested, {})
                disp = str(spec.get("display_name") or requested)
                return {
                    "ok": False,
                    "provider": requested,
                    "display_name": disp,
                    "latency_ms": 0,
                    "reply": "",
                    "error": f"本机尚未检测到 {disp}，请点击一键安装或指定可执行路径。",
                    "need_install": True,
                    "need_auth": False,
                }
            if requested in ("openai_api", "anthropic_api", "gemini_api"):
                name_map = {
                    "openai_api": "OpenAI API",
                    "anthropic_api": "Anthropic API",
                    "gemini_api": "Gemini API",
                }
                disp = name_map[requested]
                return {
                    "ok": False,
                    "provider": requested,
                    "display_name": disp,
                    "latency_ms": 0,
                    "reply": "",
                    "error": f"尚未配置 {disp} 的 API Key，请先填入后测试。",
                    "need_install": False,
                    "need_auth": False,
                }
            if requested == "openai_compatible":
                return {
                    "ok": False,
                    "provider": requested,
                    "display_name": "OpenAI 兼容接口",
                    "latency_ms": 0,
                    "reply": "",
                    "error": "请先填写 OpenAI 兼容接口的 Base URL（如 http://127.0.0.1:11434/v1）。",
                    "need_install": False,
                    "need_auth": False,
                }
            return {
                "ok": False,
                "provider": self.provider,
                "display_name": info["display_name"],
                "latency_ms": 0,
                "reply": "",
                "error": "尚未配置可用的 AI 模型（请选择已登录的本地 CLI 或填写 API Key）。",
                "need_install": False,
                "need_auth": False,
            }

        t0 = time.perf_counter()
        try:
            reply = self.generate_text("Reply with exactly: OK", tier="tier1")
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": True,
                "provider": self.provider,
                "display_name": info["display_name"],
                "latency_ms": elapsed_ms,
                "reply": reply.strip()[:200],
                "error": "",
                "need_install": False,
                "need_auth": False,
            }
        except Exception as exc:
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            err_msg = str(exc)[:400]
            need_auth = _is_auth_error(err_msg)
            if not need_auth and self.provider in CLI_PROVIDERS:
                probe = probe_cli_auth_status(self.provider, self._find_cli_bin(self.provider))
                if probe.get("logged_in") is False:
                    need_auth = True
            return {
                "ok": False,
                "provider": self.provider,
                "display_name": info["display_name"],
                "latency_ms": elapsed_ms,
                "reply": "",
                "error": err_msg,
                "need_install": False,
                "need_auth": need_auth,
            }

    def _load_skill_text(self) -> str:
        if self.settings.skill_path.exists():
            return self.settings.skill_path.read_text(encoding="utf-8")
        return "Write a concise, source-grounded technical summary in Simplified Chinese."

    def _load_scoring_skill_text(self) -> str:
        if self.settings.scoring_skill_path.exists():
            return self.settings.scoring_skill_path.read_text(encoding="utf-8")
        return ""

    # --- Low-level generation primitives ---

    def _generate_via_gemini_api(
        self,
        prompt: str,
        *,
        model: str,
        system_instruction: str | None = None,
        pdf_bytes: bytes | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        from google import genai
        from google.genai import types

        if self._genai_client is None:
            api_key = self._get_gemini_api_key()
            if not api_key:
                raise RuntimeError("GEMINI_API_KEY is not configured.")
            self._genai_client = genai.Client(api_key=api_key)

        contents: list = []
        if pdf_bytes:
            contents.append(types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"))
        contents.append(prompt)

        cfg_kwargs: dict = {}
        if system_instruction:
            cfg_kwargs["system_instruction"] = system_instruction
        if response_mime_type:
            cfg_kwargs["response_mime_type"] = response_mime_type

        config = types.GenerateContentConfig(**cfg_kwargs) if cfg_kwargs else None
        resp = self._genai_client.models.generate_content(
            model=model,
            contents=contents,
            config=config,
        )
        return (resp.text or "").strip()

    @staticmethod
    def _extract_openai_content(data: dict[str, Any]) -> str:
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError(f"OpenAI response missing choices: {str(data)[:240]}")
        msg = choices[0].get("message") or {}
        content = msg.get("content", "")
        if isinstance(content, list):
            parts = [
                str(p.get("text", ""))
                for p in content
                if isinstance(p, dict) and p.get("text")
            ]
            return "\n".join(parts).strip()
        return str(content or "").strip()

    def _generate_via_openai_api(
        self,
        prompt: str,
        *,
        model: str,
        system_instruction: str | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        api_key = self._get_openai_api_key()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured.")
        base_url = (self._get_openai_base_url() or "https://api.openai.com/v1").rstrip("/")
        url = f"{base_url}/chat/completions"

        messages: list[dict[str, str]] = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {"model": model, "messages": messages}
        if response_mime_type == "application/json":
            combined = f"{system_instruction or ''}\n{prompt}".lower()
            if "json" in combined and not model.lower().startswith(("o1-mini", "o1-preview")):
                payload["response_format"] = {"type": "json_object"}

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"OpenAI API error (HTTP {resp.status_code}): {resp.text[:300]}")
        return self._extract_openai_content(resp.json())

    def _generate_via_openai_compatible(
        self,
        prompt: str,
        *,
        model: str,
        system_instruction: str | None = None,
    ) -> str:
        base_url = self._get_openai_base_url().rstrip("/")
        if not base_url:
            raise RuntimeError("OPENAI_BASE_URL is not configured for openai_compatible provider.")
        url = f"{base_url}/chat/completions"

        messages: list[dict[str, str]] = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {"model": model or "default", "messages": messages}
        headers = {"Content-Type": "application/json"}
        api_key = self._get_openai_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"OpenAI-compatible API error (HTTP {resp.status_code}): {resp.text[:300]}")
        return self._extract_openai_content(resp.json())

    def _generate_via_anthropic_api(
        self,
        prompt: str,
        *,
        model: str,
        system_instruction: str | None = None,
    ) -> str:
        api_key = self._get_anthropic_api_key()
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured.")
        url = "https://api.anthropic.com/v1/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        }
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 8192,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system_instruction:
            payload["system"] = system_instruction

        with httpx.Client(timeout=180.0) as client:
            resp = client.post(url, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Anthropic API error (HTTP {resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        blocks = data.get("content") or []
        texts = [
            str(b.get("text", ""))
            for b in blocks
            if isinstance(b, dict) and b.get("type") == "text"
        ]
        return "\n".join(texts).strip()

    def _generate_via_claude_code(
        self,
        prompt: str,
        *,
        model: str = "",
        system_instruction: str | None = None,
        timeout_sec: int = 240,
    ) -> str:
        cli = self._find_cli_bin("claude_code")
        if not cli:
            raise RuntimeError("Claude Code CLI (`claude`) not found.")
        cmd = [cli, "-p", "--output-format", "text"]
        if model:
            cmd.extend(["--model", model])
        if system_instruction:
            cmd.extend(["--system-prompt", system_instruction])

        env = build_cli_subprocess_env(cli, "claude_code")

        proc = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env=env,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"Claude Code CLI failed (code {proc.returncode}): {err[:300]}")
        return proc.stdout.strip()

    def _generate_via_codex_cli(
        self,
        prompt: str,
        *,
        model: str = "",
        system_instruction: str | None = None,
        timeout_sec: int = 240,
    ) -> str:
        cli = self._find_cli_bin("codex_cli")
        if not cli:
            raise RuntimeError("Codex CLI (`codex`) not found.")
        full_prompt = f"{system_instruction}\n\n---\n\n{prompt}" if system_instruction else prompt

        tmp_fd, tmp_name = tempfile.mkstemp(prefix="paperflow_codex_", suffix=".txt")
        os.close(tmp_fd)
        out_path = Path(tmp_name)
        env = build_cli_subprocess_env(cli, "codex_cli")
        try:
            cmd = [
                cli,
                "exec",
                "--skip-git-repo-check",
                "--color",
                "never",
                "-o",
                str(out_path),
            ]
            if model:
                cmd.extend(["-m", model])
            cmd.append("-")

            proc = subprocess.run(
                cmd,
                input=full_prompt,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                env=env,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).strip()
                raise RuntimeError(f"Codex CLI failed (code {proc.returncode}): {err[:300]}")
            file_out = out_path.read_text(encoding="utf-8").strip() if out_path.is_file() else ""
            return file_out or proc.stdout.strip()
        finally:
            out_path.unlink(missing_ok=True)

    def _generate_via_gemini_cli(
        self,
        prompt: str,
        *,
        model: str = "",
        system_instruction: str | None = None,
        timeout_sec: int = 240,
    ) -> str:
        cli = self._find_cli_bin("gemini_cli")
        if not cli:
            raise RuntimeError("Gemini CLI (`gemini`) not found.")
        full_prompt = f"{system_instruction}\n\n---\n\n{prompt}" if system_instruction else prompt
        cmd = [cli, "-p", "", "--output-format", "text"]
        if model:
            cmd.extend(["-m", model])
        env = build_cli_subprocess_env(cli, "gemini_cli")

        proc = subprocess.run(
            cmd,
            input=full_prompt,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env=env,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"Gemini CLI failed (code {proc.returncode}): {err[:300]}")
        return proc.stdout.strip()

    def _generate_via_agy(
        self,
        prompt: str,
        *,
        model: str,
        effort: str = "medium",
        timeout_sec: int = 240,
    ) -> str:
        cli = self._agy_cmd()
        cmd = [
            cli,
            "-p",
            prompt,
            "--model",
            model,
            "--effort",
            effort,
            "--disable-slash-commands",
            "--output-format",
            "text",
            "--print-timeout",
            f"{timeout_sec}s",
        ]
        env = build_cli_subprocess_env(cli, "agy_cli")

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec + 15, env=env)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise RuntimeError(f"agy CLI failed (code {proc.returncode}): {err[:300]}")
        return proc.stdout.strip()

    def generate_text(
        self,
        prompt: str,
        *,
        tier: str = "tier1",  # tier1 | tier2 | deep
        system_instruction: str | None = None,
        pdf_bytes: bytes | None = None,
        response_mime_type: str | None = None,
    ) -> str:
        model = self._resolve_model(tier)
        effort = "high" if tier == "deep" else ("medium" if tier == "tier2" else "low")

        if self.provider == "gemini_api":
            return self._generate_via_gemini_api(
                prompt,
                model=model,
                system_instruction=system_instruction,
                pdf_bytes=pdf_bytes,
                response_mime_type=response_mime_type,
            )

        if self.provider == "openai_api":
            return self._generate_via_openai_api(
                prompt,
                model=model,
                system_instruction=system_instruction,
                response_mime_type=response_mime_type,
            )

        if self.provider == "anthropic_api":
            return self._generate_via_anthropic_api(
                prompt,
                model=model,
                system_instruction=system_instruction,
            )

        if self.provider == "openai_compatible":
            return self._generate_via_openai_compatible(
                prompt,
                model=model,
                system_instruction=system_instruction,
            )

        if self.provider == "claude_code":
            return self._generate_via_claude_code(
                prompt,
                model=model,
                system_instruction=system_instruction,
            )

        if self.provider == "codex_cli":
            return self._generate_via_codex_cli(
                prompt,
                model=model,
                system_instruction=system_instruction,
            )

        if self.provider == "gemini_cli":
            return self._generate_via_gemini_cli(
                prompt,
                model=model,
                system_instruction=system_instruction,
            )

        if self.provider == "agy_cli":
            full_prompt = f"{system_instruction}\n\n---\n\n{prompt}" if system_instruction else prompt
            return self._generate_via_agy(full_prompt, model=model, effort=effort)

        raise RuntimeError(
            "No authenticated LLM provider configured "
            "(connect Claude Code / Codex / Gemini CLI / Antigravity CLI, or configure an API key in Settings)."
        )

    # --- High-level PaperFlow tasks ---

    @staticmethod
    def _build_tier1_context(item: RawResearchItem, *, max_chars: int = 12000) -> tuple[str, str]:
        """Assemble full-coverage Tier-1 scoring context preserving both opening method & tail results.

        Avoids the classic bug of preferring truncated `item.abstract` over full `item.raw_content`
        (which cuts off experiment tables, quantitative results, and linked arXiv/GitHub sections).
        Returns (excerpt_text, input_completeness).
        """
        raw_text = (item.raw_content or "").strip()
        abs_text = (item.abstract or "").strip()

        if raw_text and abs_text:
            # Prefer full raw_content; prepend abstract if it adds distinct content (e.g. official arXiv abstract)
            if abs_text[:160].lower() in raw_text.lower():
                combined = raw_text
            else:
                combined = f"## Abstract\n{abs_text}\n\n## Full Page & Linked Artifacts\n{raw_text}"
        else:
            combined = raw_text or abs_text

        extra = item.extra or {}
        enrichment_sources = list(extra.get("enrichment_sources") or [])
        has_enriched_links = (
            "arxiv" in enrichment_sources
            or "github_readme" in enrichment_sources
            or "## Linked arXiv Paper" in combined
            or "## Linked GitHub Repository" in combined
        )

        if len(combined) < 180:
            completeness = "excerpt_incomplete"
        elif item.source_type in ("blog", "tech_report"):
            completeness = "project_page_enriched" if has_enriched_links else "blog_post"
        elif item.source_type == "social":
            completeness = "thread_only"
        elif len(combined) > 4500:
            completeness = "full_text"
        else:
            completeness = "abstract_only"

        if len(combined) <= max_chars:
            return combined, completeness

        # Head + Tail budget: keep opening (motivation/method) + closing (experiments/tables/linked arXiv & GitHub)
        head_budget = int(max_chars * 0.55)
        tail_budget = max_chars - head_budget - 48
        trimmed = (
            f"{combined[:head_budget].rstrip()}\n\n"
            f"[...middle excerpt omitted for length; tail results & linked artifacts preserved below...]\n\n"
            f"{combined[-tail_budget:].lstrip()}"
        )
        return trimmed, completeness

    def evaluate_tier1(self, item: RawResearchItem) -> Tier1Evaluation:
        """Calibrated Robotics/AI Tier-1 scoring governed by skills/paper-scoring/SKILL.md."""
        interests, anti = self._get_profile_texts()
        scoring_skill = self._load_scoring_skill_text()
        excerpt, input_completeness = self._build_tier1_context(item, max_chars=12500)
        src_type_map = {
            "paper": "paper",
            "tech_report": "tech_blog",
            "blog": "tech_blog",
            "social": "x_post",
        }
        rubric_source_type = src_type_map.get(item.source_type, "paper")
        extra = item.extra or {}
        hf_urls = list(extra.get("hf_urls") or [])
        enrichment_sources = list(extra.get("enrichment_sources") or [])
        arxiv_ref = (
            f"https://arxiv.org/abs/{item.arxiv_id} (PDF: {item.pdf_url or item.related_pdf_url or f'https://arxiv.org/pdf/{item.arxiv_id}.pdf'})"
            if item.arxiv_id
            else (item.pdf_url or item.related_pdf_url or "None stated")
        )

        prompt = f"""请严格按照系统指令中的 `paper-scoring` Skill 评分标准（含反膨胀分布、多产物融合核验、Robotics 现实校验、红旗封顶与精炼单段速览要点规范）对以下条目评分，并只输出一个合法 JSON 对象。

关键要求：
1. 请**通读全部正文及末尾关联的 arXiv 论文摘要、GitHub 仓库说明与 Hugging Face 开源资产**，严禁只读开头引言而遗漏后半段的方法架构、数据规模、真机/仿真定量实验表与基线对比。
2. `tldr_zh` 必须严格按照 Skill 第 8 节输出**单段连贯、通顺、高信息密度的纯文本简体中文**（2~3 句，约 120~200 字，自然交代痛点、核心方法与关键定量实验结果；**严禁换行分点、严禁使用任何小标题前缀（如「核心问题与方法：」「数据与系统：」「核心实验：」「开源与局限：」）、严禁 Markdown 标记或额外注释**，也严禁空泛套话或中英文半截截断）。
3. `why_it_matters` 用**严格 1 句简洁简体中文**说明对该研究方向的实际启发与关键局限，不加前缀标签或多余注释。
4. 若 `input_completeness == "excerpt_incomplete"` 且已存在关联 arXiv/GitHub 链接，请标注 `extraction_incomplete` 而非误判为营销空壳 `vaporware_no_technical_details`。

用户重点关注方向：
{interests}

用户明确跳过方向（Anti-interests）：
{anti}

待评分条目：
- source_type: {rubric_source_type}
- input_completeness: {input_completeness}
- 来源通道: {item.source_name}
- 原文链接: {item.canonical_url}
- 标题: {item.title}
- 作者: {", ".join(item.authors[:12]) or "未披露"}
- 分类/标签: {", ".join(item.categories) or "无"}
- 社区热度 (upvotes): {item.upvotes}
- 关联论文 (arXiv / PDF): {arxiv_ref}
- 关联代码仓库 (GitHub): {", ".join(item.github_urls) or "None stated"}
- 关联开源模型/数据集 (Hugging Face): {", ".join(hf_urls[:8]) or "None stated"}
- 已融合上下文来源: {", ".join(enrichment_sources) or "primary_only"}
- 正文与关联产物内容：
{excerpt}
"""
        if self.provider != "heuristic":
            try:
                raw = self.generate_text(
                    prompt,
                    tier="tier1",
                    system_instruction=scoring_skill or None,
                    response_mime_type="application/json",
                )
                data = _extract_json_block(raw)
                return self._parse_tier1_json(data)
            except Exception as exc:
                msg = str(exc)
                logger.warning("Tier-1 LLM failed for %s (%s); using heuristic scoring.", item.id, msg)
                if _is_auth_error(msg):
                    logger.warning("Disabling %s for remaining items in this batch due to auth error.", self.provider)
                    self.provider = "heuristic"

        return self._heuristic_tier1(item)

    def evaluate_tier1_batch(
        self,
        items: list[RawResearchItem],
        *,
        batch_size: int = 8,
    ) -> dict[str, Tier1Evaluation]:
        """Fast batched Tier-1 scoring governed by skills/paper-scoring/SKILL.md.

        Scores up to `batch_size` items per AI call for ~8x speedup and better
        comparative anti-inflation calibration, with per-item fallback on partial results.
        """
        if not items:
            return {}
        if self.provider == "heuristic":
            return {it.id: self._heuristic_tier1(it) for it in items}

        interests, anti = self._get_profile_texts()
        scoring_skill = self._load_scoring_skill_text()
        src_type_map = {
            "paper": "paper",
            "tech_report": "tech_blog",
            "blog": "tech_blog",
            "social": "x_post",
        }

        results: dict[str, Tier1Evaluation] = {}
        chunk_size = max(1, min(batch_size, 10))
        for start in range(0, len(items), chunk_size):
            batch = items[start : start + chunk_size]
            if len(batch) == 1:
                results[batch[0].id] = self.evaluate_tier1(batch[0])
                continue

            entries_payload = []
            for it in batch:
                ctx, completeness = self._build_tier1_context(it, max_chars=3600)
                ex = it.extra or {}
                entries_payload.append(
                    {
                        "id": it.id,
                        "source_type": src_type_map.get(it.source_type, "paper"),
                        "input_completeness": completeness,
                        "source_name": it.source_name,
                        "canonical_url": it.canonical_url,
                        "title": it.title,
                        "categories": it.categories[:5],
                        "upvotes": it.upvotes,
                        "arxiv_id": it.arxiv_id or "",
                        "github_urls": it.github_urls[:2],
                        "hf_urls": list(ex.get("hf_urls") or [])[:4],
                        "enrichment_sources": list(ex.get("enrichment_sources") or []),
                        "excerpt": ctx,
                    }
                )

            prompt = f"""请严格按照系统指令中的 `paper-scoring` Skill 评分标准（6 维 0.5 步长子分、反膨胀分布、多产物融合核验、Robotics 现实校验、红旗封顶与精炼单段速览要点规范）对以下 {len(batch)} 条文献进行横向校准评分。

要求：
1. 每条的 `tldr_zh` 必须用**单段连贯、通顺、高信息密度的纯文本简体中文**总结（2~3 句，约 120~200 字，自然交代痛点、核心方法与关键定量结果/实证），务必通读全文与末尾定量结果/关联产物；**严禁使用换行分点、任何小标题前缀（如「核心问题与方法：」「核心实验：」等）、Markdown 符号或额外注释**，也严禁半截截断或只写引言。
2. 每条的 `why_it_matters` 用**严格 1 句简洁简体中文**说明对该研究方向的实际启发与最关键短板，不加前缀标签或多余注释。
3. 附带内部核验字段 `evidence_audit`（含硬件/仿真、实验规模与 OOD、关键定量指标、开源与关联产物核验）。
4. 仅输出一个严格合法的 JSON 对象，结构如下：
{{
  "items": [
    {{
      "id": "与输入完全一致的 id",
      "input_completeness": "project_page_enriched | blog_post | abstract_only | full_text | thread_only | excerpt_incomplete",
      "final_score": 7.5,
      "tier": "S_BREAKTHROUGH | A_MUST_READ | B_SKIM | C_ARCHIVE",
      "recommendation": "deep_read | skim | archive",
      "auto_deep_read": false,
      "confidence": 0.78,
      "one_line_rationale": "Single crisp sentence explaining score, key strength, and primary limitation.",
      "tldr_zh": "完整简体中文单段速览（2~3句纯文本，无小标题、无分点换行、无多余注释）",
      "why_it_matters": "1句简洁简体中文价值与局限点评",
      "tags": ["VLA", "Sim2Real"],
      "evidence_audit": {{
        "hardware_or_sim": "...",
        "eval_scale_and_ood": "...",
        "artifacts_available": "...",
        "key_quant_claim": "...",
        "linked_artifacts": "..."
      }},
      "sub_scores": {{
        "topic_fit": {{"score": 8.5, "justification": "简短英文或中文理由"}},
        "novelty": {{"score": 7.5, "justification": "..."}},
        "experimental_rigor": {{"score": 7.0, "justification": "..."}},
        "reproducibility_openness": {{"score": 7.0, "justification": "..."}},
        "impact_generalization": {{"score": 7.5, "justification": "..."}},
        "technical_depth_clarity": {{"score": 7.5, "justification": "..."}}
      }},
      "cap_applied": {{"triggered": false, "cap_value": null, "reason": null}},
      "red_flags": []
    }}
  ]
}}

用户重点关注方向：
{interests}

用户明确跳过方向：
{anti}

待评分文献列表（JSON）：
{json.dumps(entries_payload, ensure_ascii=False)}
"""
            try:
                raw = self.generate_text(
                    prompt,
                    tier="tier1",
                    system_instruction=scoring_skill or None,
                    response_mime_type="application/json",
                )
                parsed = _extract_json_block(raw)
                arr = parsed.get("items") if isinstance(parsed, dict) else None
                if isinstance(arr, list):
                    valid_ids = {it.id for it in batch}
                    for entry in arr:
                        if not isinstance(entry, dict):
                            continue
                        eid = str(entry.get("id") or "").strip()
                        if eid in valid_ids:
                            ev = self._parse_tier1_json(entry)
                            if ev.tldr_zh and not ev.tldr_zh.startswith("[待配置"):
                                results[eid] = ev
            except Exception as exc:
                msg = str(exc)
                logger.warning("Tier-1 batch LLM failed (%s); falling back per-item.", msg)
                if _is_auth_error(msg):
                    self.provider = "heuristic"

            # Fill any missing items via single-item evaluation or heuristic
            for it in batch:
                if it.id not in results:
                    results[it.id] = self.evaluate_tier1(it)

        return results

    @staticmethod
    def _clean_sentence_excerpt(text: str, max_chars: int = 380) -> str:
        """Trim text cleanly at a sentence or word boundary without mid-word truncation."""
        cleaned = " ".join((text or "").split()).strip()
        if len(cleaned) <= max_chars:
            return cleaned
        head = cleaned[:max_chars]
        min_keep = int(max_chars * 0.45)
        for sep in ("。", ". ", "！", "! ", "？", "? ", "；", "; "):
            idx = head.rfind(sep)
            if idx >= min_keep:
                return head[: idx + len(sep.strip())].strip()
        space_idx = head.rfind(" ")
        if space_idx >= min_keep:
            return head[:space_idx].rstrip(" ,;:-") + "…"
        return head.rstrip(" ,;:-") + "…"

    @staticmethod
    def _parse_tier1_json(data: dict) -> Tier1Evaluation:
        """Map both full `paper-scoring` rubric JSON and legacy compact JSON into Tier1Evaluation."""
        score = float(data.get("final_score", data.get("relevance_score", 5.0)))
        score = round(max(0.0, min(10.0, score)), 1)

        tier = str(data.get("tier", ""))
        rec = data.get("recommendation")
        if rec not in ("deep_read", "skim", "archive"):
            if score >= 7.5 or tier in ("S_BREAKTHROUGH", "A_MUST_READ"):
                rec = "deep_read"
            elif score >= 5.5 or tier == "B_SKIM":
                rec = "skim"
            else:
                rec = "archive"

        tldr_zh = str(data.get("tldr_zh") or "").strip()
        one_line_rationale = str(data.get("one_line_rationale") or "").strip()
        why = str(data.get("why_it_matters") or one_line_rationale or "").strip()
        tags = [str(t) for t in (data.get("tags") or []) if str(t).strip()][:6]
        auto_deep = bool(data.get("auto_deep_read", score >= 7.5))

        return Tier1Evaluation(
            relevance_score=score,
            recommendation=rec,
            tldr_zh=tldr_zh,
            why_it_matters=why,
            one_line_rationale=one_line_rationale,
            tags=tags,
            tier=tier,
            auto_deep_read=auto_deep,
            sub_scores=data.get("sub_scores") if isinstance(data.get("sub_scores"), dict) else {},
            red_flags=data.get("red_flags") if isinstance(data.get("red_flags"), list) else [],
            evidence_audit=data.get("evidence_audit") if isinstance(data.get("evidence_audit"), dict) else {},
            cap_applied=data.get("cap_applied") if isinstance(data.get("cap_applied"), dict) else {},
            input_completeness=str(data.get("input_completeness") or "").strip(),
            confidence=float(data.get("confidence", 0.7)),
        )

    def _heuristic_tier1(self, item: RawResearchItem) -> Tier1Evaluation:
        """Zero-LLM deterministic keyword relevance scoring so ingestion never blocks."""
        haystack = f"{item.title} {item.abstract} {' '.join(item.categories)}".lower()
        keyword_weights = {
            "vla": 3.0,
            "vision-language-action": 3.5,
            "embodied": 2.5,
            "manipulation": 2.5,
            "bimanual": 2.5,
            "dexterous": 2.5,
            "robot": 2.0,
            "world model": 2.5,
            "sim-to-real": 2.5,
            "sim2real": 2.5,
            "diffusion policy": 2.5,
            "flow matching": 2.0,
            "gaussian splatting": 2.0,
            "reinforcement learning": 1.8,
            "imitation learning": 2.0,
            "humanoid": 2.0,
            "agent": 1.5,
            "multimodal": 1.5,
            "reasoning": 1.5,
        }
        score = 3.0
        matched_tags: list[str] = []
        for kw, w in keyword_weights.items():
            if kw in haystack:
                score += w
                matched_tags.append(kw.title().replace(" ", ""))

        if item.source_name in ("physical_intelligence", "google_deepmind", "nvidia_developer"):
            score += 1.5
        if item.upvotes >= 20:
            score += 1.5
        elif item.upvotes >= 5:
            score += 0.8

        score = round(min(9.8, score), 1)
        rec = "deep_read" if score >= 8.0 else ("skim" if score >= 5.5 else "archive")
        snippet = self._clean_sentence_excerpt(item.abstract or item.raw_content, max_chars=380)
        return Tier1Evaluation(
            relevance_score=score,
            recommendation=rec,
            tldr_zh=f"[待配置 AI 模型后自动生成中文精简摘要] {snippet}",
            why_it_matters="基于本地关键词与来源权重初筛命中。" if matched_tags else "来自订阅源常规收录。",
            tags=list(dict.fromkeys(matched_tags + item.categories))[:5],
        )

    def generate_deep_summary(
        self,
        item: ResearchItem,
        *,
        full_text: str = "",
        pdf_bytes: bytes | None = None,
        use_heavy_model: bool = False,
    ) -> str:
        """Run Tier-2 deep reading strictly governed by skills/paper-summarizer/SKILL.md."""
        skill_instructions = self._load_skill_text()
        body_excerpt = full_text[:80_000] if full_text else item.abstract

        prompt = f"""请严格按照系统指令中的 `paper-summarizer` Skill 规范，为以下论文/研究博客生成高质量的 **Tier-2 深度精读卡**。

元数据：
- ID: {item.id}
- 标题: {item.title}
- 来源: {item.source_name} ({item.source_type})
- 作者: {", ".join(item.authors[:15]) or "未披露"}
- 发布时间: {item.published_at}
- 原文链接: {item.canonical_url}
- PDF 链接: {item.pdf_url or item.related_pdf_url or "无"}
- 代码链接: {", ".join(item.github_urls) or "未披露"}

{"（已附上原始 PDF 文件，请直接结合全文图表、表格和公式进行分析。）" if pdf_bytes else ""}

正文文本：
{body_excerpt}
"""
        tier = "deep" if use_heavy_model else "tier2"
        return self.generate_text(
            prompt,
            tier=tier,
            system_instruction=skill_instructions,
            pdf_bytes=pdf_bytes if self.provider == "gemini_api" else None,
        )

    def answer_library_question(
        self,
        question: str,
        contexts: list[dict],
        history: list[dict] | None = None,
    ) -> str:
        """Synthesize a cited answer across multiple retrieved papers/chunks."""
        ctx_blocks = []
        for idx, c in enumerate(contexts, start=1):
            ctx_blocks.append(
                f"[{idx}] ({c['item_id']}) {c['title']} | Section: {c.get('section_title', '')}\n{c['snippet']}"
            )
        joined = "\n\n---\n\n".join(ctx_blocks)
        hist_text = ""
        if history:
            turns = [f"{m.get('role', 'user').upper()}: {m.get('content', '')}" for m in history[-6:]]
            hist_text = "历史对话：\n" + "\n".join(turns) + "\n\n"

        prompt = f"""你是严谨的科研知识库助手。请仅基于下面检索到的论文/博客片段回答用户问题，用清晰简洁的中文作答，保留关键英文术语与 LaTeX 公式（行内用 `$...$`，独立公式用 `$$...$$`），并在每个关键论点后用 `[编号]` 标注来源引用。如果资料不足，请明确说明。

{hist_text}当前问题：{question}

检索片段：
{joined}
"""
        return self.generate_text(prompt, tier="tier2")

    def answer_paper_question(
        self,
        item: ResearchItem,
        question: str,
        *,
        full_text: str = "",
        history: list[dict] | None = None,
    ) -> str:
        """Answer a focused multi-turn question grounded in a single paper/blog."""
        body = (item.deep_summary_md or "") + "\n\n" + (full_text[:45000] if full_text else item.abstract)
        hist_text = ""
        if history:
            turns = [f"{m.get('role', 'user').upper()}: {m.get('content', '')}" for m in history[-6:]]
            hist_text = "历史对话：\n" + "\n".join(turns) + "\n\n"

        prompt = f"""你是严谨的 AI 与具身智能论文精读助手。请基于以下单篇论文/研究博客内容回答用户问题。用简洁中文作答，保留关键英文术语与 LaTeX 公式（行内 `$...$`，块级 `$$...$$`），引用关键数字或原文细节，不要编造原文未提及的事实。

文献信息：
- 标题：{item.title}
- 来源：{item.source_name} ({item.published_at[:10]})
- 链接：{item.canonical_url}

{hist_text}用户问题：{question}

文献内容：
{body[:55000]}
"""
        return self.generate_text(prompt, tier="tier2")
