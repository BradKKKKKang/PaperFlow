from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from paperflow.api import create_app
from paperflow.config import load_settings
from paperflow.llm.cli_auth import (
    _extract_auth_url,
    _extract_device_code,
    _extract_local_callback_url,
    build_cli_subprocess_env,
    find_cli_binary,
    probe_cli_auth_status,
    redact_sensitive_text,
    sanitize_display_path,
)
from paperflow.llm.client import LLMClient
from paperflow.pipeline.app_settings import AppSettingsManager
from paperflow.storage.sqlite_repo import SQLiteRepository

REPO_ROOT = Path(__file__).resolve().parent.parent

_CLEAN_ENV_VARS = (
    "PAPERFLOW_LLM_PROVIDER",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "CODEX_BIN",
    "CLAUDE_BIN",
    "GEMINI_CLI_BIN",
    "AGY_BIN",
    "NVM_BIN",
    "PNPM_HOME",
    "VOLTA_HOME",
    "BUN_INSTALL",
)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _CLEAN_ENV_VARS:
        monkeypatch.delenv(key, raising=False)


def _make_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "pf_ws"
    ws.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "config.yaml", ws / "config.yaml")
    shutil.copy2(REPO_ROOT / "WATCHLIST_SEED.yaml", ws / "WATCHLIST_SEED.yaml")
    return ws


def test_nvm_codex_discovery_and_semver_alias_priority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    nvm_v18 = fake_home / ".nvm" / "versions" / "node" / "v18.19.0" / "bin"
    nvm_v20 = fake_home / ".nvm" / "versions" / "node" / "v20.18.0" / "bin"
    nvm_v18.mkdir(parents=True)
    nvm_v20.mkdir(parents=True)

    codex_v18 = nvm_v18 / "codex"
    codex_v20 = nvm_v20 / "codex"
    codex_v18.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    codex_v20.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    codex_v18.chmod(0o755)
    codex_v20.chmod(0o755)

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    # Without default alias -> picks highest semver (v20.18.0)
    found = find_cli_binary("codex_cli")
    assert found == str(codex_v20)
    assert sanitize_display_path(found, home=fake_home) == "~/.nvm/versions/node/v20.18.0/bin/codex"

    # Subprocess env prepends the CLI's own NVM bin dir to PATH so `#!/usr/bin/env node` resolves Node 20
    env = build_cli_subprocess_env(found, "codex_cli")
    path_parts = env["PATH"].split(os.pathsep)
    assert path_parts[0] == str(nvm_v20)

    # With explicit NVM default alias pointing to 18 -> respects default alias first
    alias_dir = fake_home / ".nvm" / "alias"
    alias_dir.mkdir(parents=True, exist_ok=True)
    (alias_dir / "default").write_text("18\n", encoding="utf-8")
    assert find_cli_binary("codex_cli") == str(codex_v18)


def test_macos_fnm_discovery_and_path_secret_sanitization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "mac_user"
    fnm_bin = fake_home / "Library" / "Application Support" / "fnm" / "node-versions" / "v22.11.0" / "installation" / "bin"
    fnm_bin.mkdir(parents=True)
    gemini_bin = fnm_bin / "gemini"
    gemini_bin.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    gemini_bin.chmod(0o755)

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    found = find_cli_binary("gemini_cli")
    assert found == str(gemini_bin)
    assert sanitize_display_path(found, home=fake_home) == (
        "~/Library/Application Support/fnm/node-versions/v22.11.0/installation/bin/gemini"
    )

    noisy_log = (
        f"Loaded config from {fake_home}/.codex/config.toml\n"
        "Authorization: Bearer supersecrettoken987654321\n"
        '{"access_token": "tok_secret_value_12345"}\n'
    )
    redacted = redact_sensitive_text(noisy_log, home=fake_home)
    assert str(fake_home) not in redacted
    assert "~/.codex/config.toml" in redacted
    assert "supersecrettoken987654321" not in redacted
    assert "tok_secret_value_12345" not in redacted


def test_extract_wrapped_oauth_url_and_device_code():
    wrapped = (
        "Your browser should open automatically. If not:\n\n"
        " https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=107100\n"
        " 6060591-abc.apps.googleusercontent.com&response_type=code&state=xyz123\n\n"
        "  (1–20 of 24 lines)\n"
    )
    url = _extract_auth_url(wrapped)
    assert url == (
        "https://accounts.google.com/o/oauth2/auth?access_type=offline"
        "&client_id=1071006060591-abc.apps.googleusercontent.com&response_type=code&state=xyz123"
    )

    device_text = (
        "Visit https://auth.openai.com/codex/device\n"
        "Enter this one-time code: ABCD-9K2M1\n"
    )
    assert _extract_auth_url(device_text) == "https://auth.openai.com/codex/device"
    assert _extract_device_code(device_text) == "ABCD-9K2M1"


def test_probe_cli_auth_status_for_all_four_clis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    bin_dir = tmp_path / "bins"
    bin_dir.mkdir()

    # 1. Codex logged in vs logged out
    codex_ok = bin_dir / "codex_ok"
    codex_ok.write_text("#!/bin/sh\necho 'Logged in using ChatGPT'\nexit 0\n", encoding="utf-8")
    codex_ok.chmod(0o755)
    st = probe_cli_auth_status("codex_cli", str(codex_ok))
    assert st["logged_in"] is True
    assert "ChatGPT" in st["auth_detail"]

    codex_no = bin_dir / "codex_no"
    codex_no.write_text("#!/bin/sh\necho 'Not logged in' >&2\nexit 1\n", encoding="utf-8")
    codex_no.chmod(0o755)
    assert probe_cli_auth_status("codex_cli", str(codex_no))["logged_in"] is False

    # 2. Claude Code JSON status
    claude_ok = bin_dir / "claude_ok"
    claude_ok.write_text(
        '#!/bin/sh\necho \'{"loggedIn":true,"authMethod":"oauth_token"}\'\nexit 0\n',
        encoding="utf-8",
    )
    claude_ok.chmod(0o755)
    cst = probe_cli_auth_status("claude_code", str(claude_ok))
    assert cst["logged_in"] is True
    assert "oauth_token" in cst["auth_detail"]

    claude_no = bin_dir / "claude_no"
    claude_no.write_text('#!/bin/sh\necho \'{"loggedIn":false}\'\nexit 0\n', encoding="utf-8")
    claude_no.chmod(0o755)
    assert probe_cli_auth_status("claude_code", str(claude_no))["logged_in"] is False

    # 3. Gemini CLI credential file check
    gemini_bin = bin_dir / "gemini"
    gemini_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    gemini_bin.chmod(0o755)
    assert probe_cli_auth_status("gemini_cli", str(gemini_bin))["logged_in"] is False
    (fake_home / ".gemini").mkdir(parents=True)
    (fake_home / ".gemini" / "oauth_creds.json").write_text('{"access_token":"tok"}', encoding="utf-8")
    assert probe_cli_auth_status("gemini_cli", str(gemini_bin))["logged_in"] is True

    # 4. Antigravity CLI models check
    agy_ok = bin_dir / "agy_ok"
    agy_ok.write_text("#!/bin/sh\necho 'gemini-4-neon-high\tGemini 4 Neon'\nexit 0\n", encoding="utf-8")
    agy_ok.chmod(0o755)
    assert probe_cli_auth_status("agy_cli", str(agy_ok))["logged_in"] is True

    agy_no = bin_dir / "agy_no"
    agy_no.write_text("#!/bin/sh\necho 'Error: Please sign in' >&2\nexit 1\n", encoding="utf-8")
    agy_no.chmod(0o755)
    assert probe_cli_auth_status("agy_cli", str(agy_no))["logged_in"] is False


def test_interactive_pty_oauth_session_and_code_submission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    fake_home = tmp_path / "home"
    nvm_bin = fake_home / ".nvm" / "versions" / "node" / "v20.18.0" / "bin"
    nvm_bin.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    state_file = tmp_path / "claude_authed"
    mock_claude = nvm_bin / "claude"
    mock_claude.write_text(
        f"""#!/bin/sh
if [ "$1" = "auth" ] && [ "$2" = "status" ]; then
  if [ -f "{state_file}" ]; then
    echo '{{"loggedIn":true,"authMethod":"oauth_token"}}'
  else
    echo '{{"loggedIn":false}}'
  fi
  exit 0
fi
if [ "$1" = "auth" ] && [ "$2" = "login" ]; then
  echo "Opening browser to sign in..."
  echo "If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?state=test123"
  printf "Paste code here if prompted > "
  read code
  if [ "$code" = "AUTH-CODE-99" ]; then
    touch "{state_file}"
    echo "Login successful!"
    exit 0
  fi
  echo "Invalid code" >&2
  exit 1
fi
exit 0
""",
        encoding="utf-8",
    )
    mock_claude.chmod(0o755)

    app = create_app(root_dir=ws, enable_scheduler=False)
    client = TestClient(app)

    # 1. Detect finds claude inside NVM bin and reports installed=True, logged_in=False
    with patch.object(AppSettingsManager, "_probe_rsshub", return_value=False):
        det = client.get("/api/settings/detect").json()
    assert det["clis"]["claude_code"]["installed"] is True
    assert det["clis"]["claude_code"]["path"] == str(mock_claude)
    assert det["clis"]["claude_code"]["display_path"] == "~/.nvm/versions/node/v20.18.0/bin/claude"
    assert det["clis"]["claude_code"]["logged_in"] is False

    # 2. Test connection on unlogged CLI returns actionable need_auth=True immediately
    tst = client.post("/api/settings/llm/test", json={"provider": "claude_code"}).json()
    assert tst["ok"] is False
    assert tst["need_auth"] is True
    assert tst["provider"] == "claude_code"

    # 3. Start OAuth login -> returns auth_url & needs_code_input immediately
    start_resp = client.post("/api/settings/llm/auth/start", json={"provider": "claude_code"})
    assert start_resp.status_code == 200
    sdata = start_resp.json()
    assert sdata["session_id"]
    assert sdata["auth_url"] == "https://claude.com/cai/oauth/authorize?state=test123"
    assert sdata["needs_code_input"] is True
    assert sdata["status"] == "awaiting_code"

    # 4. Submit authorization code via /input -> session completes and transitions to succeeded
    inp_resp = client.post(
        f"/api/settings/llm/auth/{sdata['session_id']}/input",
        json={"code": "AUTH-CODE-99"},
    )
    assert inp_resp.status_code == 200

    final_state = None
    for _ in range(30):
        st_resp = client.get(f"/api/settings/llm/auth/{sdata['session_id']}").json()
        if st_resp["status"] in ("succeeded", "failed"):
            final_state = st_resp
            break
        time.sleep(0.1)

    assert final_state is not None
    assert final_state["status"] == "succeeded"
    assert final_state["logged_in"] is True

    # 5. Re-detect now shows logged_in=True
    with patch.object(AppSettingsManager, "_probe_rsshub", return_value=False):
        det2 = client.get("/api/settings/detect").json()
    assert det2["clis"]["claude_code"]["logged_in"] is True


def test_save_llm_validation_and_clears_stale_base_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    fake_home = tmp_path / "empty_home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    settings = load_settings(root_dir=ws)
    repo = SQLiteRepository(settings.sqlite_path)
    mgr = AppSettingsManager(settings, repo)
    llm = LLMClient(settings)

    # Rejects saving an uninstalled CLI or empty API key instead of silently saving "未配置 AI"
    with pytest.raises(ValueError, match="Codex CLI"):
        mgr.save_llm_settings(llm, {"provider": "codex_cli"})

    with pytest.raises(ValueError, match="OpenAI API Key"):
        mgr.save_llm_settings(llm, {"provider": "openai_api"})

    with pytest.raises(ValueError, match="Base URL"):
        mgr.save_llm_settings(llm, {"provider": "openai_compatible"})

    # Configure Ollama compatible endpoint, then switch to official openai_api -> clears stale local base_url!
    mgr.save_llm_settings(
        llm,
        {
            "provider": "openai_compatible",
            "base_url": "http://127.0.0.1:11434/v1",
            "tier1_model": "qwen2.5:14b",
        },
    )
    assert settings.env.openai_base_url == "http://127.0.0.1:11434/v1"

    mgr.save_llm_settings(
        llm,
        {
            "provider": "openai_api",
            "api_key": "sk-test-openai-mock-123456",
        },
    )
    assert llm.provider == "openai_api"
    assert settings.env.openai_base_url == ""

    # Testing missing CLI returns need_install=True instead of heuristic
    t_missing = mgr.test_llm_settings(llm, {"provider": "gemini_cli"})
    assert t_missing["ok"] is False
    assert t_missing["need_install"] is True
    assert t_missing["provider"] == "gemini_cli"


def test_extract_auth_url_never_returns_localhost_listener_and_parses_callback():
    # Chunk 1 of `codex login` only prints the local callback server banner
    assert _extract_auth_url("Starting local login server on http://localhost:1455.\n") == ""
    assert _extract_auth_url("Callback ready at http://127.0.0.1:1455/oauth/callback\n") == ""

    full = (
        "Starting local login server on http://localhost:1455.\n"
        "If your browser did not open, navigate to this URL to authenticate:\n\n"
        "https://auth.openai.com/oauth/authorize?response_type=code&client_id=app_123"
        "&redirect_uri=http%3A%2F%2F127.0.0.1%3A1455%2Fauth%2Fcallback&state=abc_xyz\n"
    )
    auth_url = _extract_auth_url(full)
    assert auth_url.startswith("https://auth.openai.com/oauth/authorize?")
    assert _extract_local_callback_url(auth_url) == "http://127.0.0.1:1455/auth/callback"
    assert _extract_local_callback_url("https://auth.openai.com/codex/device") == ""


def test_codex_oauth_split_chunks_and_loopback_callback_forwarding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = _make_workspace(tmp_path)
    fake_home = tmp_path / "home"
    nvm_bin = fake_home / ".nvm" / "versions" / "node" / "v20.20.1" / "bin"
    nvm_bin.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    import socket as _socket

    with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        cb_port = s.getsockname()[1]

    state_file = tmp_path / "codex_authed"
    py_bin = os.sys.executable
    mock_codex = nvm_bin / "codex"
    mock_codex.write_text(
        f"""#!{py_bin}
import http.server
import pathlib
import sys
import time
import urllib.parse

state_file = pathlib.Path({str(state_file)!r})
args = sys.argv[1:]
if args == ["login", "status"]:
    if state_file.exists():
        print("Logged in using ChatGPT")
        sys.exit(0)
    print("Not logged in", file=sys.stderr)
    sys.exit(1)

if args[:1] == ["login"]:
    port = {cb_port}
    # Deliberately flush localhost banner BEFORE printing the real auth.openai.com URL
    print(f"Starting local login server on http://localhost:{{port}}.", flush=True)
    time.sleep(0.15)
    url = (
        f"https://auth.openai.com/oauth/authorize?response_type=code&client_id=test"
        f"&redirect_uri=http%3A%2F%2F127.0.0.1%3A{{port}}%2Fauth%2Fcallback&state=st_ok_123"
    )
    print("If your browser did not open, navigate to this URL to authenticate:\\n", flush=True)
    print(url, flush=True)

    done = {{"ok": False}}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            pass

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if parsed.path == "/auth/callback" and qs.get("state") == ["st_ok_123"] and qs.get("code") == ["ac.good"]:
                state_file.write_text("ok", encoding="utf-8")
                done["ok"] = True
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"Login OK")
            else:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"State mismatch")

    srv = http.server.HTTPServer(("127.0.0.1", port), Handler)
    srv.timeout = 0.2
    deadline = time.time() + 10.0
    while not done["ok"] and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    sys.exit(0 if done["ok"] else 1)
""",
        encoding="utf-8",
    )
    mock_codex.chmod(0o755)

    app = create_app(root_dir=ws, enable_scheduler=False)
    client = TestClient(app)

    start = client.post("/api/settings/llm/auth/start", json={"provider": "codex_cli"})
    assert start.status_code == 200
    sdata = start.json()
    sid = sdata["session_id"]
    assert sdata["status"] == "awaiting_browser"
    assert sdata["auth_url"].startswith("https://auth.openai.com/oauth/authorize?")
    assert sdata["callback_url"] == f"http://127.0.0.1:{cb_port}/auth/callback"

    # Reject mismatched host/port callback URL (prevents SSRF)
    bad_cb = client.post(
        f"/api/settings/llm/auth/{sid}/input",
        json={"code": "http://127.0.0.1:9999/auth/callback?code=ac.good&state=st_ok_123"},
    )
    assert bad_cb.status_code == 400

    # Forward matching local callback URL -> completes Codex login cleanly
    good_cb = client.post(
        f"/api/settings/llm/auth/{sid}/input",
        json={"code": f"http://127.0.0.1:{cb_port}/auth/callback?code=ac.good&state=st_ok_123"},
    )
    assert good_cb.status_code == 200

    final_state = None
    for _ in range(30):
        st = client.get(f"/api/settings/llm/auth/{sid}").json()
        if st["status"] in ("succeeded", "failed"):
            final_state = st
            break
        time.sleep(0.1)

    assert final_state is not None
    assert final_state["status"] == "succeeded"
    assert final_state["logged_in"] is True
