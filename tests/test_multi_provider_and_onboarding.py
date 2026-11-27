from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from fastapi.testclient import TestClient

from paperflow.api import create_app
from paperflow.config import EnvSettings, enforce_loopback_host, load_settings
from paperflow.llm.client import LLMClient
from paperflow.models import RawResearchItem, ResearchItem
from paperflow.pipeline.app_settings import AppSettingsManager, _mask_secret
from paperflow.pipeline.diagram_gen import build_fallback_svg
from paperflow.pipeline.watchlist_evolver import SocialBackendConfig
from paperflow.storage.sqlite_repo import SQLiteRepository

REPO_ROOT = Path(__file__).resolve().parent.parent

_LLM_ENV_VARS = (
    "PAPERFLOW_LLM_PROVIDER",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "CODEX_BIN",
    "CLAUDE_BIN",
    "GEMINI_CLI_BIN",
    "AGY_BIN",
    "PAPERFLOW_TIER1_MODEL",
    "PAPERFLOW_TIER2_MODEL",
    "PAPERFLOW_DEEP_MODEL",
    "X_BEARER_TOKEN",
    "RSSHUB_BASE_URL",
    "GDRIVE_RCLONE_REMOTE",
    "PAPERFLOW_HOST",
)


@pytest.fixture(autouse=True)
def _clean_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests strictly isolated from host shell env vars."""
    for key in _LLM_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def _make_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "pf_ws"
    ws.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "config.yaml", ws / "config.yaml")
    shutil.copy2(REPO_ROOT / "WATCHLIST_SEED.yaml", ws / "WATCHLIST_SEED.yaml")
    for rel in (
        "skills/paper-scoring/SKILL.md",
        "skills/paper-summarizer/SKILL.md",
        "skills/topic-radar/SKILL.md",
    ):
        src = REPO_ROOT / rel
        if src.is_file():
            dst = ws / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    return ws


def _make_fake_bin(tmp_path: Path, name: str) -> Path:
    p = tmp_path / "fake_bin" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("#!/bin/sh\necho OK\n", encoding="utf-8")
    p.chmod(0o755)
    return p


# ---------------------------------------------------------------------------
# 1. Config defaults & portable paths
# ---------------------------------------------------------------------------


def test_env_settings_defaults_have_no_hardcoded_user_paths():
    env = EnvSettings(_env_file=None)
    assert env.agy_bin == ""
    assert env.obsidian_vault_path == "~/Obsidian Vault"
    assert env.paperflow_llm_provider == "auto"
    assert env.paperflow_host == "127.0.0.1"
    assert env.gdrive_rclone_remote == ""
    assert not env.agy_bin.startswith("/home/")
    assert not env.obsidian_vault_path.startswith("/home/")


def test_enforce_loopback_host_blocks_lan_exposure():
    assert enforce_loopback_host(None) == "127.0.0.1"
    assert enforce_loopback_host("") == "127.0.0.1"
    assert enforce_loopback_host("127.0.0.1") == "127.0.0.1"
    assert enforce_loopback_host("localhost") == "localhost"
    assert enforce_loopback_host("::1") == "::1"
    # Non-loopback LAN/wildcard addresses must be coerced back to 127.0.0.1
    assert enforce_loopback_host("0.0.0.0") == "127.0.0.1"
    assert enforce_loopback_host("10.0.0.15") == "127.0.0.1"
    assert enforce_loopback_host("192.168.1.20") == "127.0.0.1"


# ---------------------------------------------------------------------------
# 2. Multi-provider LLMClient resolution & provider_info()
# ---------------------------------------------------------------------------


def test_auto_provider_priority_api_then_cli_then_heuristic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    settings = load_settings(root_dir=ws)

    # Isolate home & PATH so no real host CLIs interfere
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    # 1. Nothing configured -> heuristic
    client = LLMClient(settings)
    assert client.provider == "heuristic"
    assert client.provider_info()["configured"] is False
    assert client.provider_info()["auth_mode"] == "none"
    assert client.provider_info()["display_name"] == "未配置 AI"

    # 2. CLIs alone: gemini_cli < codex_cli < claude_code < agy_cli
    gemini_bin = _make_fake_bin(tmp_path, "gemini")
    codex_bin = _make_fake_bin(tmp_path, "codex")
    claude_bin = _make_fake_bin(tmp_path, "claude")

    settings.env.gemini_cli_bin = str(gemini_bin)
    client.apply_runtime_config({})
    assert client.provider == "gemini_cli"

    settings.env.codex_bin = str(codex_bin)
    client.apply_runtime_config({})
    assert client.provider == "codex_cli"

    settings.env.claude_bin = str(claude_bin)
    client.apply_runtime_config({})
    assert client.provider == "claude_code"

    # Author local setup: ~/.local/bin/agy exists with PAPERFLOW_LLM_PROVIDER=auto -> resolves to agy_cli!
    agy_bin = fake_home / ".local" / "bin" / "agy"
    agy_bin.parent.mkdir(parents=True, exist_ok=True)
    agy_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    client.apply_runtime_config({})
    assert client.provider == "agy_cli"
    info = client.provider_info()
    assert info["display_name"] == "Gemini 4"
    assert info["short_label"] == "Gemini 4"
    assert info["heavy_label"] == "Carbon 深度推理"
    assert info["tier1_model"] == "gemini-4-hydrogen"
    assert info["tier2_model"] == "gemini-4-neon"
    assert info["deep_model"] == "gemini-4-carbon"
    assert info["configured"] is True
    assert info["auth_mode"] == "cli"

    # 3. API keys take priority over local CLIs: openai_compatible < openai_api < anthropic_api < gemini_api
    settings.env.openai_base_url = "http://127.0.0.1:11434/v1"
    client.apply_runtime_config({})
    assert client.provider == "openai_compatible"
    assert client.provider_info()["display_name"] == "OpenAI 兼容模型"

    settings.env.openai_api_key = "sk-openai-test"
    client.apply_runtime_config({})
    assert client.provider == "openai_api"
    assert client.provider_info()["display_name"] == "OpenAI"
    assert client.provider_info()["short_label"] == "GPT"

    settings.env.anthropic_api_key = "sk-ant-test"
    client.apply_runtime_config({})
    assert client.provider == "anthropic_api"
    assert client.provider_info()["display_name"] == "Claude"
    assert client.provider_info()["heavy_label"] == "Opus 深度推理"

    with patch("google.genai.Client") as mock_genai:
        settings.env.gemini_api_key = "AIza-test-key"
        client.apply_runtime_config({})
        assert client.provider == "gemini_api"
        assert client.provider_info()["display_name"] == "Gemini"
        mock_genai.assert_called_once_with(api_key="AIza-test-key")


# ---------------------------------------------------------------------------
# 3. Provider invocation tests (CLIs + REST APIs + Heuristic)
# ---------------------------------------------------------------------------


def test_claude_code_cli_invocation_strips_claudecode_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    fake_claude = _make_fake_bin(tmp_path, "claude")
    settings.env.paperflow_llm_provider = "claude_code"
    settings.env.claude_bin = str(fake_claude)
    monkeypatch.setenv("CLAUDECODE", "1")

    client = LLMClient(settings)
    assert client.provider == "claude_code"
    info = client.provider_info()
    assert info["display_name"] == "Claude Code"
    assert info["short_label"] == "Claude"
    assert info["heavy_label"] == "Opus 深度推理"
    assert info["deep_model"] == "opus"

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="OK from claude\n", stderr="")

    with patch("subprocess.run", side_effect=fake_run):
        out = client.generate_text("Hello world", tier="deep", system_instruction="Be concise")

    assert out == "OK from claude"
    assert captured["cmd"] == [
        str(fake_claude),
        "-p",
        "--output-format",
        "text",
        "--model",
        "opus",
        "--system-prompt",
        "Be concise",
    ]
    assert captured["kwargs"]["input"] == "Hello world"
    assert "CLAUDECODE" not in captured["kwargs"]["env"]


def test_codex_cli_invocation_reads_output_file_and_cleans_up(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    fake_codex = _make_fake_bin(tmp_path, "codex")
    settings.env.paperflow_llm_provider = "codex_cli"
    settings.env.codex_bin = str(fake_codex)

    client = LLMClient(settings, runtime_overrides={"tier2_model": "gpt-5-codex"})
    assert client.provider == "codex_cli"
    assert client.provider_info()["display_name"] == "Codex"
    assert client.provider_info()["heavy_label"] == "Codex 深度推理"

    seen_out_path: list[Path] = []

    def fake_run(cmd, **kwargs):
        o_idx = cmd.index("-o")
        out_path = Path(cmd[o_idx + 1])
        seen_out_path.append(out_path)
        out_path.write_text("Codex file result\n", encoding="utf-8")
        assert cmd[0] == str(fake_codex)
        assert cmd[1] == "exec"
        assert "--skip-git-repo-check" in cmd
        assert "--color" in cmd and "never" in cmd
        assert "-m" in cmd and "gpt-5-codex" in cmd
        assert cmd[-1] == "-"
        assert "SYS" in kwargs["input"] and "USER" in kwargs["input"]
        return SimpleNamespace(returncode=0, stdout="noisy stdout", stderr="")

    with patch("subprocess.run", side_effect=fake_run):
        out = client.generate_text("USER", tier="tier2", system_instruction="SYS")

    assert out == "Codex file result"
    assert len(seen_out_path) == 1
    assert not seen_out_path[0].exists()


def test_gemini_cli_and_agy_cli_invocations(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    fake_gemini = _make_fake_bin(tmp_path, "gemini")
    fake_agy = _make_fake_bin(tmp_path, "agy")

    settings.env.paperflow_llm_provider = "gemini_cli"
    settings.env.gemini_cli_bin = str(fake_gemini)
    client = LLMClient(settings)
    assert client.provider == "gemini_cli"
    assert client.provider_info()["display_name"] == "Gemini CLI"

    with patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="gemini reply", stderr="")) as mock_run:
        out = client.generate_text("prompt text", tier="tier1")
    assert out == "gemini reply"
    args, kwargs = mock_run.call_args
    assert args[0] == [str(fake_gemini), "-p", "", "--output-format", "text"]
    assert kwargs["input"] == "prompt text"

    # Switch live to agy_cli
    settings.env.agy_bin = str(fake_agy)
    client.apply_runtime_config({"llm_provider": "agy_cli"})
    assert client.provider == "agy_cli"
    with patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="agy reply", stderr="")) as mock_run:
        out2 = client.generate_text("deep prompt", tier="deep")
    assert out2 == "agy reply"
    cmd = mock_run.call_args[0][0]
    assert cmd[0] == str(fake_agy)
    assert "--model" in cmd and "gemini-4-carbon" in cmd
    assert "--effort" in cmd and "high" in cmd


def test_openai_api_and_anthropic_api_and_openai_compatible(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    settings = load_settings(root_dir=ws)

    # 1. OpenAI API
    settings.env.paperflow_llm_provider = "openai_api"
    settings.env.openai_api_key = "sk-openai-123456"
    client = LLMClient(settings)
    assert client.provider == "openai_api"

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"choices": [{"message": {"content": '{"ok": true}'}}]}

    with patch("httpx.Client.post", return_value=mock_resp) as mock_post:
        res = client.generate_text(
            "Return JSON",
            tier="tier1",
            system_instruction="Output valid JSON.",
            response_mime_type="application/json",
        )
    assert res == '{"ok": true}'
    url = mock_post.call_args[0][0]
    headers = mock_post.call_args[1]["headers"]
    body = mock_post.call_args[1]["json"]
    assert url == "https://api.openai.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-openai-123456"
    assert body["model"] == "gpt-4.1-mini"
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system"

    # 2. Anthropic API
    settings.env.anthropic_api_key = "sk-ant-abcdef"
    client.apply_runtime_config({"llm_provider": "anthropic_api"})
    assert client.provider == "anthropic_api"

    mock_ant = MagicMock()
    mock_ant.status_code = 200
    mock_ant.json.return_value = {
        "content": [
            {"type": "text", "text": "Part 1"},
            {"type": "text", "text": "Part 2"},
        ]
    }
    with patch("httpx.Client.post", return_value=mock_ant) as mock_post:
        res = client.generate_text("Analyze", tier="tier2", system_instruction="Be precise")
    assert res == "Part 1\nPart 2"
    url = mock_post.call_args[0][0]
    headers = mock_post.call_args[1]["headers"]
    body = mock_post.call_args[1]["json"]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "sk-ant-abcdef"
    assert headers["anthropic-version"] == "2023-06-01"
    assert body["max_tokens"] == 8192
    assert body["system"] == "Be precise"
    assert body["model"] == "claude-sonnet-4-5-20250929"

    # 3. OpenAI-compatible (Ollama, no API key required, inherits tier1_model for deep)
    settings.env.openai_api_key = ""
    client.apply_runtime_config(
        {
            "llm_provider": "openai_compatible",
            "openai_base_url": "http://127.0.0.1:11434/v1/",
            "tier1_model": "qwen2.5:14b",
        }
    )
    assert client.provider == "openai_compatible"
    mock_ollama = MagicMock()
    mock_ollama.status_code = 200
    mock_ollama.json.return_value = {"choices": [{"message": {"content": "OK"}}]}
    with patch("httpx.Client.post", return_value=mock_ollama) as mock_post:
        res = client.generate_text("Ping", tier="deep")
    assert res == "OK"
    url = mock_post.call_args[0][0]
    headers = mock_post.call_args[1]["headers"]
    body = mock_post.call_args[1]["json"]
    assert url == "http://127.0.0.1:11434/v1/chat/completions"
    assert "Authorization" not in headers
    assert body["model"] == "qwen2.5:14b"


def test_heuristic_tldr_prefix_test_connection_and_model_agnostic_diagram(tmp_path: Path):
    ws = _make_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    settings.env.paperflow_llm_provider = "heuristic"
    client = LLMClient(settings)

    raw = RawResearchItem(
        id="arxiv_2601.00001",
        source_type="paper",
        source_name="arxiv",
        title="DexVLA: Bimanual Dexterous Manipulation",
        abstract="We propose a vision-language-action model for dexterous manipulation.",
        canonical_url="https://arxiv.org/abs/2601.00001",
    )
    ev = client.evaluate_tier1(raw)
    assert ev.tldr_zh.startswith("[待配置 AI 模型后自动生成中文精简摘要]")
    assert "Gemini" not in ev.tldr_zh
    assert "agy" not in ev.tldr_zh

    probe = client.test_connection()
    assert probe["ok"] is False
    assert probe["provider"] == "heuristic"
    assert probe["error"]

    item = ResearchItem(
        id=raw.id,
        source_type=raw.source_type,
        source_name=raw.source_name,
        title=raw.title,
        abstract=raw.abstract,
        canonical_url=raw.canonical_url,
        tldr_zh=ev.tldr_zh,
    )
    svg = build_fallback_svg(item, style="paper-figure")
    assert "Gemini 4" not in svg
    import xml.etree.ElementTree as ET

    plain_text = "".join(ET.fromstring(svg).itertext())
    assert "已接入的AI模型" in "".join(plain_text.split())


# ---------------------------------------------------------------------------
# 4. AppSettingsManager unit tests (isolated in tmp_path)
# ---------------------------------------------------------------------------


def test_app_settings_onboarding_default_and_secret_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    # Pre-seed an isolated .env with comments to verify comments & existing keys survive upsert
    ws_env = ws / ".env"
    ws_env.write_text("# My comment\nNOTION_API_KEY=keep_me\n", encoding="utf-8")

    settings = load_settings(root_dir=ws)
    repo = SQLiteRepository(settings.sqlite_path)
    mgr = AppSettingsManager(settings, repo)
    llm = LLMClient(settings)

    # Fresh empty DB -> onboarding_completed defaults to False
    initial = mgr.get_app_settings(llm)
    assert initial["onboarding_completed"] is False
    assert initial["pet_enabled"] is True

    # Populated DB (without explicit saved onboarding_completed) -> defaults to True
    repo.upsert_item(
        ResearchItem(
            id="arxiv_2601.99999",
            source_type="paper",
            source_name="arxiv",
            title="Test Robotics Paper",
            abstract="Abstract",
            canonical_url="https://arxiv.org/abs/2601.99999",
        )
    )
    assert mgr.get_health_summary(llm)["onboarding_completed"] is True

    # Save OpenAI API key -> writes tmp ws .env with 0o600, masks readout, switches live
    secret = "sk-proj-supersecret9876543210"
    res = mgr.save_llm_settings(
        llm,
        {
            "provider": "openai_api",
            "api_key": secret,
            "tier1_model": "gpt-4.1-mini",
        },
    )
    assert res["ok"] is True
    assert res["llm"]["provider"] == "openai_api"
    assert llm.provider == "openai_api"

    mode = stat.S_IMODE(os.stat(ws_env).st_mode)
    assert mode == 0o600
    env_text = ws_env.read_text(encoding="utf-8")
    assert "# My comment" in env_text
    assert "NOTION_API_KEY=keep_me" in env_text
    assert f"OPENAI_API_KEY={secret}" in env_text
    assert "PAPERFLOW_LLM_PROVIDER=openai_api" in env_text

    readout = mgr.get_app_settings(llm)
    assert readout["llm"]["has_openai_key"] is True
    assert readout["llm"]["masked_keys"]["openai"] == _mask_secret(secret)
    assert secret not in str(readout)

    # Switching provider clears stale custom tier1_model override cleanly
    res2 = mgr.save_llm_settings(
        llm,
        {
            "provider": "anthropic_api",
            "api_key": "sk-ant-key1234567890",
        },
    )
    assert res2["llm"]["provider"] == "anthropic_api"
    assert res2["llm"]["tier1_model"] == "claude-haiku-4-5-20251001"


def test_configure_rsshub_and_preferences_persist_safely(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    settings = load_settings(root_dir=ws)
    repo = SQLiteRepository(settings.sqlite_path)
    mgr = AppSettingsManager(settings, repo)
    llm = LLMClient(settings)
    social_cfg = SocialBackendConfig(x_bearer_token="", rsshub_base_url="")

    # 1. Preferences toggle x_enabled=False updates config.yaml
    pref = mgr.save_preferences(llm, {"pet_enabled": False, "x_enabled": False}, social_cfg=social_cfg)
    assert pref == {
        "ok": True,
        "app_settings": {
            "onboarding_completed": False,
            "pet_enabled": False,
            "x_enabled": False,
            "rsshub_configured": False,
            "x_api_configured": False,
            "storage_mode": "local",
            "gdrive_configured": False,
        },
    }
    assert settings.config.watchlist.social_enabled is False
    cfg_yaml = yaml.safe_load((ws / "config.yaml").read_text(encoding="utf-8"))
    assert cfg_yaml["watchlist"]["social_enabled"] is False

    # 2. Configure RSSHub with auth_token + start_docker=True when Docker is NOT installed
    token = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    with patch.object(AppSettingsManager, "_probe_rsshub", return_value=False):
        out = mgr.configure_rsshub(
            llm,
            {
                "auth_token": token,
                "proxy_uri": "http://127.0.0.1:7890",
                "start_docker": True,
            },
            social_cfg=social_cfg,
        )

    assert out["ok"] is False
    assert out["rsshub_token_configured"] is True
    assert out["x_enabled"] is True
    assert "Docker" in out["message"]
    assert token not in out["message"]
    assert token not in out["docker_output"]

    rsshub_env = ws / "deploy" / "rsshub" / ".env"
    assert rsshub_env.is_file()
    assert stat.S_IMODE(os.stat(rsshub_env).st_mode) == 0o600
    assert f"TWITTER_AUTH_TOKEN={token}" in rsshub_env.read_text(encoding="utf-8")
    assert "PROXY_URI=http://127.0.0.1:7890" in rsshub_env.read_text(encoding="utf-8")
    assert social_cfg.rsshub_base_url == "http://127.0.0.1:1200"

    # 3. Configure RSSHub with mocked Docker success + healthy probe
    (ws / "deploy" / "rsshub" / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/docker" if cmd == "docker" else None)
    with (
        patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="Container started", stderr="")),
        patch.object(AppSettingsManager, "_probe_rsshub", return_value=True),
    ):
        out2 = mgr.configure_rsshub(
            llm,
            {"auth_token": token, "start_docker": True},
            social_cfg=social_cfg,
        )
    assert out2["ok"] is True
    assert out2["rsshub_reachable"] is True
    assert out2["rsshub_token_configured"] is True
    assert "Container started" in out2["docker_output"]


# ---------------------------------------------------------------------------
# 5. FastAPI TestClient API Contract Tests
# ---------------------------------------------------------------------------


def test_settings_and_health_api_endpoints_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    fake_claude = _make_fake_bin(tmp_path, "claude")
    monkeypatch.setattr(shutil, "which", lambda cmd: str(fake_claude) if cmd == "claude" else None)

    app = create_app(root_dir=ws, enable_scheduler=False)
    client = TestClient(app)

    # 1. GET /api/health has exact locked `llm` & `app_settings` alongside legacy fields
    h = client.get("/api/health")
    assert h.status_code == 200
    hd = h.json()
    assert hd["status"] == "ok"
    assert hd["llm_provider"] == "claude_code"
    assert set(hd["llm"].keys()) == {
        "provider",
        "display_name",
        "short_label",
        "tier1_model",
        "tier2_model",
        "deep_model",
        "heavy_label",
        "configured",
        "auth_mode",
    }
    assert hd["llm"]["display_name"] == "Claude Code"
    assert hd["llm"]["short_label"] == "Claude"
    assert set(hd["app_settings"].keys()) == {
        "onboarding_completed",
        "pet_enabled",
        "x_enabled",
        "rsshub_configured",
        "x_api_configured",
        "storage_mode",
        "gdrive_configured",
    }
    assert hd["app_settings"]["onboarding_completed"] is False
    assert hd["app_settings"]["storage_mode"] == "local"
    assert hd["app_settings"]["gdrive_configured"] is False

    # 1b. CORS strictly allows app://paperflow & local loopback origins, rejects LAN/remote origins,
    #     and backend does NOT serve a web page at /
    cors_app = client.get("/api/health", headers={"Origin": "app://paperflow"})
    assert cors_app.headers.get("access-control-allow-origin") == "app://paperflow"
    cors_local = client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
    assert cors_local.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
    cors_lan = client.get("/api/health", headers={"Origin": "http://192.168.1.50:8765"})
    assert cors_lan.headers.get("access-control-allow-origin") is None
    assert client.get("/").status_code == 404

    # 1c. Per-launch Desktop IPC token rejects unauthorized local callers
    secured_app = create_app(root_dir=ws, enable_scheduler=False, ipc_token="secret-desktop-ipc-token")
    secured_client = TestClient(secured_app)
    assert secured_client.get("/api/health").status_code == 401
    assert secured_client.get("/api/health", headers={"X-PaperFlow-Token": "wrong"}).status_code == 401
    assert secured_client.get("/api/health", headers={"X-PaperFlow-Token": "secret-desktop-ipc-token"}).status_code == 200

    # 2. GET /api/settings/app
    s_resp = client.get("/api/settings/app")
    assert s_resp.status_code == 200
    sd = s_resp.json()
    assert set(sd.keys()) == {"onboarding_completed", "pet_enabled", "x_enabled", "llm", "x", "storage"}
    assert set(sd["storage"].keys()) == {
        "mode",
        "data_dir",
        "sqlite_path",
        "lancedb_dir",
        "archive_dir",
        "gdrive_rclone_remote",
        "gdrive_configured",
    }
    assert sd["storage"]["mode"] == "local"
    assert sd["storage"]["gdrive_rclone_remote"] == ""
    assert sd["storage"]["gdrive_configured"] is False
    assert set(sd["llm"].keys()) == {
        "requested_provider",
        "active_provider",
        "display_name",
        "short_label",
        "heavy_label",
        "tier1_model",
        "tier2_model",
        "deep_model",
        "openai_base_url",
        "cli_bin",
        "has_openai_key",
        "has_anthropic_key",
        "has_gemini_key",
        "masked_keys",
        "configured",
        "auth_mode",
    }
    assert set(sd["x"].keys()) == {
        "enabled",
        "rsshub_base_url",
        "has_x_bearer_token",
        "rsshub_token_configured",
    }

    # 3. GET /api/settings/detect
    with patch.object(AppSettingsManager, "_probe_rsshub", return_value=False):
        d_resp = client.get("/api/settings/detect")
    assert d_resp.status_code == 200
    dd = d_resp.json()
    assert set(dd.keys()) == {
        "clis",
        "docker_installed",
        "rclone_installed",
        "rsshub_reachable",
        "rsshub_token_configured",
        "rsshub_base_url",
    }
    assert set(dd["clis"].keys()) == {"claude_code", "codex_cli", "gemini_cli", "agy_cli"}
    assert dd["clis"]["claude_code"]["installed"] is True
    assert dd["clis"]["claude_code"]["path"] == str(fake_claude)
    assert dd["clis"]["claude_code"]["hint"] == "claude login"
    assert dd["clis"]["codex_cli"]["installed"] is False

    # 4. POST /api/settings/llm (rejects invalid provider with 400, accepts valid provider)
    bad = client.post("/api/settings/llm", json={"provider": "nonexistent_llm"})
    assert bad.status_code == 400

    ok_llm = client.post(
        "/api/settings/llm",
        json={
            "provider": "openai_api",
            "api_key": "sk-test-api-999999999",
            "tier1_model": "gpt-4.1-mini",
        },
    )
    assert ok_llm.status_code == 200
    assert ok_llm.json()["ok"] is True
    assert ok_llm.json()["llm"]["provider"] == "openai_api"

    # 5. POST /api/settings/llm/test (tests candidate without mutating active provider)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"content": [{"type": "text", "text": "OK"}]}
    with patch("httpx.Client.post", return_value=mock_resp):
        test_res = client.post(
            "/api/settings/llm/test",
            json={"provider": "anthropic_api", "api_key": "sk-ant-temp-test"},
        )
    assert test_res.status_code == 200
    td = test_res.json()
    assert td["ok"] is True
    assert td["provider"] == "anthropic_api"
    assert td["display_name"] == "Claude"
    assert td["reply"] == "OK"
    # Active provider remains openai_api
    assert client.get("/api/health").json()["llm"]["provider"] == "openai_api"

    # 6. POST /api/settings/preferences
    pref_res = client.post(
        "/api/settings/preferences",
        json={"pet_enabled": False, "x_enabled": False},
    )
    assert pref_res.status_code == 200
    assert pref_res.json()["ok"] is True
    assert pref_res.json()["app_settings"]["pet_enabled"] is False
    assert pref_res.json()["app_settings"]["x_enabled"] is False

    # 7. POST /api/settings/rsshub/configure
    with patch.object(AppSettingsManager, "_probe_rsshub", return_value=True):
        rss_res = client.post(
            "/api/settings/rsshub/configure",
            json={
                "auth_token": "abcdef0123456789abcdef0123456789abcdef01",
                "rsshub_base_url": "http://127.0.0.1:1200",
                "start_docker": False,
                "x_enabled": True,
            },
        )
    assert rss_res.status_code == 200
    rd = rss_res.json()
    assert set(rd.keys()) == {
        "ok",
        "rsshub_reachable",
        "rsshub_token_configured",
        "x_enabled",
        "message",
        "docker_output",
    }
    assert rd["ok"] is True
    assert rd["rsshub_reachable"] is True
    assert rd["rsshub_token_configured"] is True
    assert rd["x_enabled"] is True

    # 8. POST /api/settings/storage (user chooses local vs optional Google Drive rclone backup)
    bad_storage = client.post("/api/settings/storage", json={"mode": "local_with_gdrive", "gdrive_rclone_remote": ""})
    assert bad_storage.status_code == 400
    bad_fmt = client.post("/api/settings/storage", json={"mode": "local_with_gdrive", "gdrive_rclone_remote": "gdrive_only"})
    assert bad_fmt.status_code == 400

    ok_gdrive = client.post(
        "/api/settings/storage",
        json={"mode": "local_with_gdrive", "gdrive_rclone_remote": "gdrive:PaperFlow"},
    )
    assert ok_gdrive.status_code == 200
    assert ok_gdrive.json()["storage"]["mode"] == "local_with_gdrive"
    assert ok_gdrive.json()["storage"]["gdrive_configured"] is True
    assert ok_gdrive.json()["storage"]["gdrive_rclone_remote"] == "gdrive:PaperFlow"
    assert "GDRIVE_RCLONE_REMOTE=gdrive:PaperFlow" in (ws / ".env").read_text(encoding="utf-8")

    back_local = client.post("/api/settings/storage", json={"mode": "local"})
    assert back_local.status_code == 200
    assert back_local.json()["storage"]["mode"] == "local"
    assert back_local.json()["storage"]["gdrive_configured"] is False
    sync_blocked = client.post("/api/sync/gdrive?dry_run=true")
    assert sync_blocked.status_code == 200
    assert sync_blocked.json()["ok"] is False
    assert "仅本地" in sync_blocked.json()["reason"]

    # 9. POST /api/settings/complete-onboarding
    done_res = client.post(
        "/api/settings/complete-onboarding",
        json={"pet_enabled": True, "x_enabled": True},
    )
    assert done_res.status_code == 200
    assert done_res.json()["ok"] is True
    assert done_res.json()["app_settings"]["onboarding_completed"] is True
    assert done_res.json()["app_settings"]["pet_enabled"] is True

    # 9. Model-agnostic 503 message on /api/items/{id}/rescore in heuristic mode
    client.post("/api/settings/llm", json={"provider": "heuristic"})
    app.state.paperflow.repo.upsert_item(
        ResearchItem(
            id="arxiv_2602.12345",
            source_type="paper",
            source_name="arxiv",
            title="Robot Control",
            abstract="Control paper",
            canonical_url="https://arxiv.org/abs/2602.12345",
        )
    )
    rescore_res = client.post("/api/items/arxiv_2602.12345/rescore")
    assert rescore_res.status_code == 503
    detail = rescore_res.json()["detail"]
    assert "Gemini/agy" not in detail
    assert "未配置 AI" in detail
