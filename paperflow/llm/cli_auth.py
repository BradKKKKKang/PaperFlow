from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import pty
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import termios
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

logger = logging.getLogger(__name__)

# Canonical CLI provider metadata
CLI_PROVIDER_SPECS: dict[str, dict[str, Any]] = {
    "claude_code": {
        "cmd": "claude",
        "display_name": "Claude Code",
        "hint": "claude login",
        "env_var": "claude_bin",
        "npm_pkg": "@anthropic-ai/claude-code",
        "install_cmd": "npm install -g @anthropic-ai/claude-code",
    },
    "codex_cli": {
        "cmd": "codex",
        "display_name": "Codex CLI",
        "hint": "codex login",
        "env_var": "codex_bin",
        "npm_pkg": "@openai/codex",
        "install_cmd": "npm install -g @openai/codex",
    },
    "gemini_cli": {
        "cmd": "gemini",
        "display_name": "Gemini CLI",
        "hint": "gemini",
        "env_var": "gemini_cli_bin",
        "npm_pkg": "@google/gemini-cli",
        "install_cmd": "npm install -g @google/gemini-cli",
    },
    "agy_cli": {
        "cmd": "agy",
        "display_name": "Antigravity CLI",
        "hint": "agy",
        "env_var": "agy_bin",
        "npm_pkg": "",
        "install_cmd": "",
    },
}

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])"
)
_URL_RE = re.compile(r"https?://[^\s<>\"'`\x00-\x1f]+")
_DEVICE_CODE_RE = re.compile(
    r"(?:code|enter|one-time|verification)[^A-Z0-9\n]{0,24}\b([A-Z0-9]{4,5}-[A-Z0-9]{4,5})\b",
    re.I,
)
_STANDALONE_CODE_RE = re.compile(r"(?m)^\s*([A-Z0-9]{4}-[A-Z0-9]{4,5})\s*$")
_AUTH_URL_PREFERRED_HOSTS = (
    "auth.openai.com",
    "chatgpt.com",
    "claude.com",
    "claude.ai",
    "console.anthropic.com",
    "accounts.google.com",
    "antigravity.google",
    "oauth",
)
_SECRET_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._\-~+/=]{8,}"), r"\1***"),
    (re.compile(r"\b(sk-(?:proj-|ant-)?[A-Za-z0-9_\-]{12,})\b"), "sk-***"),
    (re.compile(r"\b(AIza[A-Za-z0-9_\-]{16,})\b"), "AIza***"),
    (re.compile(r'(?i)("?(?:access_token|refresh_token|id_token|api_key)"?\s*[:=]\s*"?)([^"\s,}]{8,})("?)'), r"\1***\3"),
)


def strip_ansi(text: str) -> str:
    """Remove ANSI/VT100 terminal escape codes and normalize CR/LF."""
    cleaned = _ANSI_ESCAPE_RE.sub("", text or "")
    return cleaned.replace("\r\n", "\n").replace("\r", "\n")


def sanitize_display_path(raw_path: str, *, home: Path | None = None) -> str:
    """Collapse the user's home directory prefix into `~` for safe UI/log display."""
    cleaned = (raw_path or "").strip()
    if not cleaned:
        return ""
    h = home if home is not None else Path.home()
    prefixes: list[str] = []
    for cand in (h,):
        s = str(cand).rstrip(os.sep)
        if s and s not in prefixes:
            prefixes.append(s)
        try:
            rs = str(cand.resolve()).rstrip(os.sep)
            if rs and rs not in prefixes:
                prefixes.append(rs)
        except OSError:
            pass
    for prefix in sorted(prefixes, key=len, reverse=True):
        if cleaned == prefix:
            return "~"
        if cleaned.startswith(prefix + os.sep):
            return "~" + cleaned[len(prefix) :]
    return cleaned


def redact_sensitive_text(text: str, *, home: Path | None = None) -> str:
    """Sanitize terminal log snippets by collapsing home paths to `~` and redacting secret tokens."""
    out = strip_ansi(text or "")
    if not out:
        return ""
    h = home if home is not None else Path.home()
    prefixes: list[str] = []
    for cand in (h,):
        s = str(cand).rstrip(os.sep)
        if s and s not in prefixes:
            prefixes.append(s)
        try:
            rs = str(cand.resolve()).rstrip(os.sep)
            if rs and rs not in prefixes:
                prefixes.append(rs)
        except OSError:
            pass
    for prefix in sorted(prefixes, key=len, reverse=True):
        if prefix and prefix != os.sep:
            out = out.replace(prefix + os.sep, "~" + os.sep)
            out = out.replace(prefix, "~")
    for pat, repl in _SECRET_REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _semver_key(name: str) -> tuple[int, int, int, str]:
    m = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", name.strip())
    if not m:
        return (0, 0, 0, name)
    return (
        int(m.group(1) or 0),
        int(m.group(2) or 0),
        int(m.group(3) or 0),
        name,
    )


def _is_under_home(path: Path, home: Path) -> bool:
    try:
        path.resolve().relative_to(home.resolve())
        return True
    except Exception:
        return False


def _nvm_node_bin_dirs(home: Path) -> list[Path]:
    """Return installed NVM Node bin directories, preferring alias/default then highest semver."""
    versions_dir = home / ".nvm" / "versions" / "node"
    if not versions_dir.is_dir():
        return []

    all_dirs: list[Path] = []
    try:
        entries = [d for d in versions_dir.iterdir() if d.is_dir() and (d / "bin").is_dir()]
    except OSError:
        return []

    entries.sort(key=lambda d: _semver_key(d.name), reverse=True)

    # Prefer NVM's default alias if it resolves to a concrete version
    default_alias = home / ".nvm" / "alias" / "default"
    preferred_name = ""
    if default_alias.is_file():
        try:
            raw_alias = default_alias.read_text(encoding="utf-8").strip()
            if raw_alias:
                # Follow simple chained aliases inside ~/.nvm/alias/
                seen = set()
                cur = raw_alias
                while cur and cur not in seen:
                    seen.add(cur)
                    alias_file = home / ".nvm" / "alias" / cur
                    if alias_file.is_file():
                        cur = alias_file.read_text(encoding="utf-8").strip()
                    else:
                        break
                preferred_name = cur
        except OSError:
            preferred_name = ""

    if preferred_name:
        pref_norm = preferred_name.lstrip("v")
        for entry in entries:
            e_norm = entry.name.lstrip("v")
            if entry.name == preferred_name or e_norm == pref_norm or e_norm.startswith(pref_norm + "."):
                all_dirs.append(entry / "bin")
                break

    for entry in entries:
        b = entry / "bin"
        if b not in all_dirs:
            all_dirs.append(b)
    return all_dirs


def _fnm_node_bin_dirs(home: Path) -> list[Path]:
    out: list[Path] = []
    for base in (
        home / ".fnm" / "node-versions",
        home / ".local" / "share" / "fnm" / "node-versions",
        home / "Library" / "Application Support" / "fnm" / "node-versions",
    ):
        if not base.is_dir():
            continue
        try:
            entries = [d for d in base.iterdir() if d.is_dir() and (d / "installation" / "bin").is_dir()]
        except OSError:
            continue
        entries.sort(key=lambda d: _semver_key(d.name), reverse=True)
        for entry in entries:
            out.append(entry / "installation" / "bin")
    return out


def discover_user_bin_dirs(home: Path | None = None) -> list[Path]:
    """Return user-scoped CLI bin directories (nvm, fnm, volta, npm-global, pnpm, bun, .local/bin, etc.).

    All directories are anchored under `Path.home()` so tests monkeypatching `Path.home()` remain isolated.
    """
    h = home if home is not None else Path.home()
    dirs: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        key = str(p)
        if key not in seen and p.is_dir():
            seen.add(key)
            dirs.append(p)

    # Highest priority: standard user local bins
    _add(h / ".local" / "bin")
    _add(h / "bin")
    _add(h / ".gemini" / "antigravity-cli" / "bin")

    # Environment-provided user toolchains (only if anchored under home for test isolation)
    for env_key, suffix in (
        ("NVM_BIN", ""),
        ("PNPM_HOME", ""),
        ("VOLTA_HOME", "bin"),
        ("BUN_INSTALL", "bin"),
    ):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            cand = Path(raw).expanduser()
            if suffix:
                cand = cand / suffix
            if cand.is_dir() and _is_under_home(cand, h):
                _add(cand)

    # Node version managers (NVM, fnm, Volta, Mise, asdf, nodenv)
    for d in _nvm_node_bin_dirs(h):
        _add(d)
    for d in _fnm_node_bin_dirs(h):
        _add(d)

    for rel in (
        Path(".volta") / "bin",
        Path(".local") / "share" / "pnpm",
        Path("Library") / "pnpm",
        Path(".npm-global") / "bin",
        Path(".npm") / "bin",
        Path(".yarn") / "bin",
        Path(".config") / "yarn" / "global" / "node_modules" / ".bin",
        Path(".bun") / "bin",
        Path(".asdf") / "shims",
        Path(".mise") / "shims",
        Path(".local") / "share" / "mise" / "shims",
        Path(".nodenv") / "shims",
        Path(".cargo") / "bin",
    ):
        _add(h / rel)

    return dirs


def resolve_binary_candidate(candidate: str) -> str | None:
    """Resolve an explicit path or command name via PATH."""
    raw = (candidate or "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    if p.is_file():
        return str(p)
    found = shutil.which(raw)
    return found if found else None


def find_executable(cmd_name: str, explicit_candidates: list[str] | None = None) -> str | None:
    """Find an executable across explicit overrides, PATH, and user-home toolchain directories."""
    for cand in explicit_candidates or []:
        resolved = resolve_binary_candidate(cand)
        if resolved:
            return resolved

    found = shutil.which(cmd_name)
    if found:
        return found

    for bin_dir in discover_user_bin_dirs():
        cand_path = bin_dir / cmd_name
        if cand_path.is_file():
            return str(cand_path)
    return None


def find_cli_binary(
    provider_id: str,
    *,
    explicit_bin: str = "",
    settings_env: Any | None = None,
) -> str | None:
    """Locate the CLI executable for a supported CLI provider."""
    spec = CLI_PROVIDER_SPECS.get(provider_id)
    if not spec:
        return None

    explicit_list: list[str] = []
    if explicit_bin:
        explicit_list.append(explicit_bin)

    if settings_env is not None:
        env_attr = spec["env_var"]
        val = getattr(settings_env, env_attr, "")
        if val:
            explicit_list.append(str(val))

    # Preserve agy preference for ~/.local/bin/agy ahead of generic PATH if present
    home_local = Path.home() / ".local" / "bin"
    if provider_id == "agy_cli":
        explicit_list.append(str(home_local / "agy"))

    return find_executable(spec["cmd"], explicit_list)


def build_cli_subprocess_env(
    cli_path: str | None = None,
    provider_id: str | None = None,
    *,
    suppress_browser: bool = False,
) -> dict[str, str]:
    """Build a reliable subprocess environment for CLI invocation under systemd/desktop/shell.

    - Prepends the CLI's own parent directory and user Node/local toolchains to PATH so
      `#!/usr/bin/env node` scripts (codex, gemini) always resolve the right Node runtime.
    - Strips nested session variables for Claude Code.
    - Wires desktop keyring/dbus variables for agy / OAuth tools when available.
    """
    env = os.environ.copy()

    prepend_dirs: list[str] = []
    if cli_path:
        p = Path(cli_path).expanduser()
        if p.parent.is_dir():
            prepend_dirs.append(str(p.parent))
        try:
            rp = p.resolve()
            if rp.parent.is_dir() and str(rp.parent) not in prepend_dirs:
                prepend_dirs.append(str(rp.parent))
        except OSError:
            pass

    for d in discover_user_bin_dirs():
        ds = str(d)
        if ds not in prepend_dirs:
            prepend_dirs.append(ds)

    for sys_dir in ("/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin"):
        if sys_dir not in prepend_dirs and Path(sys_dir).is_dir():
            prepend_dirs.append(sys_dir)

    existing_path = env.get("PATH", "")
    existing_parts = [part for part in existing_path.split(os.pathsep) if part]
    merged_parts: list[str] = []
    seen: set[str] = set()
    for part in [*prepend_dirs, *existing_parts]:
        if part not in seen:
            seen.add(part)
            merged_parts.append(part)
    env["PATH"] = os.pathsep.join(merged_parts)

    if provider_id == "claude_code":
        env.pop("CLAUDECODE", None)
        env.pop("CLAUDE_CODE_ENTRYPOINT", None)

    if hasattr(os, "getuid"):
        uid = os.getuid()
        runtime_dir = f"/run/user/{uid}"
        bus_path = f"{runtime_dir}/bus"
        if Path(bus_path).exists():
            env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
            env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus_path}")
            if provider_id == "agy_cli" or suppress_browser:
                for k in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
                    env.pop(k, None)

    if suppress_browser:
        # Prevent backend CLI from double-opening browser or failing on headless DISPLAY;
        # PaperFlow frontend opens the captured OAuth URL directly on the user's screen.
        # Use /usr/bin/true on macOS & Linux (or shutil.which("true")) for cross-platform safety.
        noop_bin = shutil.which("true") or ("/usr/bin/true" if Path("/usr/bin/true").exists() else "/bin/true")
        env["BROWSER"] = noop_bin
        env["NO_COLOR"] = "1"
        env["TERM"] = "xterm-256color"

    return env


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = strip_ansi(text).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        parsed = json.loads(cleaned[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _has_nonempty_json_creds(path: Path, required_any_keys: tuple[str, ...] = ()) -> bool:
    if not path.is_file():
        return False
    try:
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return False
        data = json.loads(raw)
        if not isinstance(data, dict) or not data:
            return False
        if not required_any_keys:
            return True
        return any(bool(data.get(k)) for k in required_any_keys)
    except Exception:
        return False


def probe_cli_auth_status(provider_id: str, cli_path: str | None) -> dict[str, Any]:
    """Quickly probe whether an installed CLI provider is already authenticated.

    Returns:
        {"logged_in": True | False | None, "auth_detail": str}
    """
    if not cli_path:
        return {"logged_in": False, "auth_detail": "未安装"}

    home = Path.home()
    env = build_cli_subprocess_env(cli_path, provider_id)

    if provider_id == "codex_cli":
        try:
            proc = subprocess.run(
                [cli_path, "login", "status"],
                capture_output=True,
                text=True,
                timeout=4.0,
                env=env,
            )
            combined = strip_ansi(f"{proc.stdout}\n{proc.stderr}").strip()
            low = combined.lower()
            if proc.returncode == 0 and ("logged in" in low or "chatgpt" in low or "api key" in low):
                first_line = next(
                    (ln.strip() for ln in combined.splitlines() if ln.strip() and not ln.strip().startswith("WARNING:")),
                    "已登录 Codex",
                )
                return {"logged_in": True, "auth_detail": first_line}
            if "not logged in" in low or proc.returncode != 0:
                return {"logged_in": False, "auth_detail": "尚未登录"}
            # Synthetic test binary (e.g. `echo OK`)
            if _has_nonempty_json_creds(home / ".codex" / "auth.json", ("tokens", "OPENAI_API_KEY", "access_token")):
                return {"logged_in": True, "auth_detail": "已登录 Codex"}
            return {"logged_in": None, "auth_detail": "待验证"}
        except subprocess.TimeoutExpired:
            if _has_nonempty_json_creds(home / ".codex" / "auth.json", ("tokens", "OPENAI_API_KEY", "access_token")):
                return {"logged_in": True, "auth_detail": "已检测到本地登录凭证"}
            return {"logged_in": None, "auth_detail": "登录态检测超时"}
        except Exception:
            return {"logged_in": None, "auth_detail": "待验证"}

    if provider_id == "claude_code":
        try:
            proc = subprocess.run(
                [cli_path, "auth", "status"],
                capture_output=True,
                text=True,
                timeout=4.0,
                env=env,
            )
            data = _extract_json_object(proc.stdout or proc.stderr)
            if data is not None and "loggedIn" in data:
                if bool(data.get("loggedIn")):
                    method = str(data.get("authMethod") or "").strip()
                    email = str(data.get("email") or "").strip()
                    sub = str(data.get("subscriptionType") or "").strip()
                    parts = [p for p in (sub, email) if p]
                    if parts:
                        detail = f"已登录 ({' · '.join(parts)})"
                    elif method:
                        detail = f"已登录 ({method})"
                    else:
                        detail = "已登录 Claude"
                    return {"logged_in": True, "auth_detail": detail}
                return {"logged_in": False, "auth_detail": "尚未登录"}
            # Fallback for older CLI or test stub binary
            if _has_nonempty_json_creds(home / ".claude" / ".credentials.json"):
                return {"logged_in": True, "auth_detail": "已检测到本地登录凭证"}
            return {"logged_in": None, "auth_detail": "待验证"}
        except subprocess.TimeoutExpired:
            if _has_nonempty_json_creds(home / ".claude" / ".credentials.json"):
                return {"logged_in": True, "auth_detail": "已检测到本地登录凭证"}
            return {"logged_in": None, "auth_detail": "登录态检测超时"}
        except Exception:
            return {"logged_in": None, "auth_detail": "待验证"}

    if provider_id == "gemini_cli":
        if _has_nonempty_json_creds(
            home / ".gemini" / "oauth_creds.json",
            ("access_token", "refresh_token", "id_token"),
        ):
            return {"logged_in": True, "auth_detail": "已登录 Google OAuth"}
        if _has_nonempty_json_creds(home / ".gemini" / "google_accounts.json", ("active",)):
            return {"logged_in": True, "auth_detail": "已登录 Google 账号"}
        if os.environ.get("GEMINI_API_KEY", "").strip():
            return {"logged_in": True, "auth_detail": "已通过环境变量认证"}
        return {"logged_in": False, "auth_detail": "尚未登录"}

    if provider_id == "agy_cli":
        try:
            proc = subprocess.run(
                [cli_path, "models"],
                capture_output=True,
                text=True,
                timeout=5.0,
                env=env,
            )
            combined = strip_ansi(f"{proc.stdout}\n{proc.stderr}").strip()
            low = combined.lower()
            if proc.returncode == 0 and (
                "gemini" in low or "claude" in low or "models" in low or "fetching" in low
            ):
                return {"logged_in": True, "auth_detail": "已登录 Antigravity"}
            if "not signed in" in low or "please sign in" in low or "sign in" in low:
                return {"logged_in": False, "auth_detail": "尚未登录"}
            if proc.returncode == 0 and combined:
                return {"logged_in": None, "auth_detail": "待验证"}
            return {"logged_in": False, "auth_detail": "尚未登录"}
        except subprocess.TimeoutExpired:
            return {"logged_in": None, "auth_detail": "登录态检测超时"}
        except Exception:
            return {"logged_in": None, "auth_detail": "待验证"}

    return {"logged_in": None, "auth_detail": ""}


def detect_all_clis(settings_env: Any | None = None, *, probe_auth: bool = True) -> dict[str, dict[str, Any]]:
    """Detect all supported local AI CLIs (binary paths + parallel auth status + install capabilities)."""
    npm_path = find_executable("npm")
    paths: dict[str, str] = {}
    for pid in ("claude_code", "codex_cli", "gemini_cli", "agy_cli"):
        paths[pid] = find_cli_binary(pid, settings_env=settings_env) or ""

    auth_map: dict[str, dict[str, Any]] = {}
    if probe_auth:
        installed_pids = [pid for pid, p in paths.items() if p]
        if installed_pids:
            with ThreadPoolExecutor(max_workers=len(installed_pids)) as pool:
                futures = {pid: pool.submit(probe_cli_auth_status, pid, paths[pid]) for pid in installed_pids}
                for pid, fut in futures.items():
                    try:
                        auth_map[pid] = fut.result(timeout=6.0)
                    except Exception:
                        auth_map[pid] = {"logged_in": None, "auth_detail": "待验证"}

    out: dict[str, dict[str, Any]] = {}
    for pid in ("claude_code", "codex_cli", "gemini_cli", "agy_cli"):
        spec = CLI_PROVIDER_SPECS[pid]
        cli_path = paths[pid]
        installed = bool(cli_path)
        auth_info = auth_map.get(pid, {"logged_in": False if not installed else None, "auth_detail": "未安装" if not installed else "待验证"})
        can_auto_install = bool(spec["npm_pkg"] and npm_path)
        out[pid] = {
            "installed": installed,
            "path": cli_path,
            "display_path": sanitize_display_path(cli_path),
            "hint": spec["hint"],
            "logged_in": auth_info["logged_in"],
            "auth_detail": auth_info["auth_detail"],
            "can_auto_auth": installed,
            "can_auto_install": can_auto_install,
            "install_cmd": spec["install_cmd"],
        }
    return out


_LOCAL_URL_RE = re.compile(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(/|$)", re.I)


def _extract_auth_url(clean_text: str) -> str:
    """Extract the most likely non-local OAuth authorization URL from stripped terminal output."""
    if not clean_text:
        return ""
    # Rejoin soft-wrapped URLs (e.g., lines indented under a URL in narrow TTYs)
    unwrapped_lines: list[str] = []
    for raw_line in clean_text.splitlines():
        line = raw_line.rstrip()
        if unwrapped_lines and _URL_RE.search(unwrapped_lines[-1]):
            stripped = line.strip()
            # Continuation fragment of a wrapped query string (no spaces, typical URL chars)
            if (
                stripped
                and " " not in stripped
                and re.fullmatch(r"[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+", stripped)
                and not stripped.startswith(("http://", "https://"))
                and not unwrapped_lines[-1].endswith((".", ")", "]", ","))
            ):
                unwrapped_lines[-1] = unwrapped_lines[-1] + stripped
                continue
        unwrapped_lines.append(line)

    joined = "\n".join(unwrapped_lines)
    urls = [u.rstrip(".,;:)]}>\"'") for u in _URL_RE.findall(joined)]
    # Never treat localhost callback listener URLs (e.g. http://localhost:1455) as the browser login URL
    non_local = [u for u in urls if not _LOCAL_URL_RE.match(u)]
    if not non_local:
        return ""
    for host_hint in _AUTH_URL_PREFERRED_HOSTS:
        for u in non_local:
            if host_hint in u.lower():
                return u
    return non_local[0]


def _extract_local_callback_url(auth_url: str) -> str:
    """Extract canonical local loopback callback endpoint (scheme/host/port/path) from an OAuth redirect_uri."""
    if not auth_url:
        return ""
    try:
        parsed = urlparse(auth_url)
        redirects = parse_qs(parsed.query).get("redirect_uri", [])
        for raw_cb in redirects:
            cb = urlparse(raw_cb)
            if (
                cb.scheme == "http"
                and (cb.hostname or "").lower() in ("127.0.0.1", "localhost")
                and cb.port
                and 1 <= cb.port <= 65535
            ):
                path = cb.path or "/"
                return f"http://127.0.0.1:{cb.port}{path}"
    except Exception:
        return ""
    return ""


def _wait_for_port_free(port: int, timeout: float = 1.5) -> bool:
    """Wait briefly for a loopback TCP port (e.g. Codex OAuth port 1455) to be released."""
    deadline = time.time() + max(0.1, timeout)
    while True:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.15)
        try:
            in_use = sock.connect_ex(("127.0.0.1", port)) == 0
        except OSError:
            in_use = False
        finally:
            sock.close()
        if not in_use:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.05)


def _is_url_likely_terminated(clean_text: str, url: str) -> bool:
    """Return True if the extracted URL is followed by whitespace/newline (not mid-chunk)."""
    if not clean_text or not url:
        return False
    if clean_text[-1].isspace():
        return True
    tail = clean_text.rstrip(".,;:)]}>\"'")
    return not tail.endswith(url)


def _extract_device_code(clean_text: str) -> str:
    if not clean_text:
        return ""
    m = _DEVICE_CODE_RE.search(clean_text)
    if m:
        return m.group(1).upper()
    m2 = _STANDALONE_CODE_RE.search(clean_text)
    if m2:
        return m2.group(1).upper()
    return ""


def _detect_needs_code_input(clean_text: str) -> bool:
    low = (clean_text or "").lower()
    return any(
        tok in low
        for tok in (
            "paste code here",
            "enter the code",
            "enter authorization code",
            "paste the authorization code",
            "paste the code",
            "enter verification code",
        )
    )


def _set_pty_winsize(fd: int, rows: int = 50, cols: int = 2048) -> None:
    """Use a wide PTY so CLI OAuth URLs never wrap across lines."""
    try:
        winsize = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except Exception:
        pass


@dataclass
class CLIAuthSession:
    session_id: str
    provider: str
    kind: str  # "auth" | "install"
    cli_path: str = ""
    status: str = "starting"  # starting | awaiting_browser | awaiting_code | installing | succeeded | failed | cancelled
    auth_url: str = ""
    callback_url: str = ""
    device_code: str = ""
    needs_code_input: bool = False
    message: str = ""
    error: str = ""
    output: str = ""
    logged_in: bool | None = None
    auth_detail: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    _proc: subprocess.Popen | None = field(default=None, repr=False)
    _pgid: int | None = field(default=None, repr=False)
    _master_fd: int | None = field(default=None, repr=False)
    _stop_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _ready_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            tail = redact_sensitive_text(self.output)[-1200:].strip()
            return {
                "session_id": self.session_id,
                "provider": self.provider,
                "kind": self.kind,
                "status": self.status,
                "auth_url": self.auth_url,
                "callback_url": self.callback_url,
                "device_code": self.device_code,
                "needs_code_input": self.needs_code_input,
                "message": self.message,
                "error": redact_sensitive_text(self.error),
                "output_tail": tail,
                "logged_in": self.logged_in,
                "auth_detail": self.auth_detail,
                "cli_path": sanitize_display_path(self.cli_path),
            }


class CLIAuthSessionManager:
    """Manages interactive PTY OAuth login and one-click CLI install sessions."""

    def __init__(self) -> None:
        self._sessions: dict[str, CLIAuthSession] = {}
        self._lock = threading.Lock()

    def _cleanup_old_sessions(self) -> None:
        now = time.time()
        to_remove: list[str] = []
        with self._lock:
            for sid, sess in self._sessions.items():
                if sess.status in ("succeeded", "failed", "cancelled") and now - sess.updated_at > 900:
                    to_remove.append(sid)
            for sid in to_remove:
                self._sessions.pop(sid, None)

    def _terminate_session(self, sess: CLIAuthSession, mark_cancelled: bool = False) -> None:
        sess._stop_event.set()
        proc = sess._proc
        pgid = sess._pgid
        sess._pgid = None
        if proc is not None and proc.poll() is None:
            target_pgid = pgid
            if target_pgid is None:
                try:
                    target_pgid = os.getpgid(proc.pid)
                except Exception:
                    target_pgid = None
            try:
                if target_pgid is not None:
                    os.killpg(target_pgid, signal.SIGTERM)
                else:
                    proc.terminate()
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    if target_pgid is not None:
                        os.killpg(target_pgid, signal.SIGKILL)
                    else:
                        proc.kill()
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            if target_pgid is not None:
                # Reap/terminate any lingering child in the process group (e.g. native codex binary)
                try:
                    os.killpg(target_pgid, 0)
                    time.sleep(0.15)
                    os.killpg(target_pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except Exception:
                    pass
        elif pgid is not None:
            try:
                os.killpg(pgid, signal.SIGTERM)
                time.sleep(0.15)
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception:
                pass
        fd = sess._master_fd
        sess._master_fd = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if mark_cancelled:
            with sess._lock:
                if sess.status not in ("succeeded", "failed"):
                    sess.status = "cancelled"
                    sess.message = "已取消验证"
                    sess.updated_at = time.time()

    def _cancel_active_for_provider(self, provider: str, kind: str) -> None:
        active: list[CLIAuthSession] = []
        with self._lock:
            for sess in self._sessions.values():
                if sess.provider == provider and sess.kind == kind and sess.status not in (
                    "succeeded",
                    "failed",
                    "cancelled",
                ):
                    active.append(sess)
        for sess in active:
            self._terminate_session(sess, mark_cancelled=True)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            sess = self._sessions.get(session_id)
        return sess.to_dict() if sess else None

    def cancel_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            sess = self._sessions.get(session_id)
        if not sess:
            return None
        self._terminate_session(sess, mark_cancelled=True)
        return sess.to_dict()

    def submit_input(self, session_id: str, text: str) -> dict[str, Any]:
        with self._lock:
            sess = self._sessions.get(session_id)
        if not sess:
            raise KeyError("验证会话不存在或已过期")
        if sess.status in ("succeeded", "failed", "cancelled"):
            return sess.to_dict()
        clean_code = (text or "").replace("\r", "").replace("\n", "").strip()
        if not clean_code:
            raise ValueError("请输入授权码或回调链接")

        # Support forwarding a pasted local OAuth callback URL (e.g. http://127.0.0.1:1455/auth/callback?code=...&state=...)
        # directly to the session's active loopback callback server (useful for remote/LAN browsers or strict browser proxies).
        with sess._lock:
            expected_cb = sess.callback_url
        if expected_cb and clean_code.lower().startswith(("http://127.0.0.1:", "http://localhost:")):
            submitted = urlparse(clean_code)
            expected = urlparse(expected_cb)
            if (
                submitted.scheme != "http"
                or (submitted.hostname or "").lower() not in ("127.0.0.1", "localhost")
                or submitted.port != expected.port
                or (submitted.path or "/") != (expected.path or "/")
                or not submitted.query
            ):
                raise ValueError("回调链接与当前验证会话不匹配，请粘贴浏览器跳转后的完整回调地址。")
            proc = sess._proc
            if proc is None or proc.poll() is not None:
                raise RuntimeError("本地验证回调服务已结束，请重新点击「重新拉起验证」。")
            forward_url = f"http://127.0.0.1:{expected.port}{expected.path or '/'}?{submitted.query}"
            try:
                with httpx.Client(trust_env=False, timeout=10.0, follow_redirects=False) as client:
                    resp = client.get(forward_url)
            except httpx.ConnectError as exc:
                raise RuntimeError(
                    f"无法连接本地回调端口 {expected.port}，请重新拉起验证或改用设备码登录。"
                ) from exc
            except Exception as exc:
                raise RuntimeError(f"转发本地回调失败：{exc}") from exc
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"回调校验未通过（HTTP {resp.status_code}），可能是链接已过期或属于旧会话，请重新拉起验证。"
                )
            with sess._lock:
                sess.message = "已收到浏览器回调，正在完成登录..."
                sess.updated_at = time.time()
            return sess.to_dict()

        fd = sess._master_fd
        if fd is None:
            raise RuntimeError("当前验证进程已结束，请重新发起验证")
        try:
            os.write(fd, (clean_code + "\r").encode("utf-8"))
        except OSError as exc:
            raise RuntimeError(f"发送授权码失败：{exc}") from exc
        with sess._lock:
            sess.message = "已提交授权码，正在完成验证..."
            sess.updated_at = time.time()
        return sess.to_dict()

    def shutdown_all(self) -> None:
        with self._lock:
            all_sessions = list(self._sessions.values())
        for sess in all_sessions:
            if sess.status not in ("succeeded", "failed", "cancelled"):
                self._terminate_session(sess, mark_cancelled=True)

    def start_login(
        self,
        provider_id: str,
        *,
        cli_bin: str = "",
        settings_env: Any | None = None,
        force_reauth: bool = False,
        method: str = "browser",
    ) -> dict[str, Any]:
        """Start an automated interactive CLI OAuth login session and wait briefly for its auth URL."""
        self._cleanup_old_sessions()
        if provider_id not in CLI_PROVIDER_SPECS:
            raise ValueError(f"不支持自动登录的提供商: {provider_id}")

        spec = CLI_PROVIDER_SPECS[provider_id]
        cli_path = find_cli_binary(provider_id, explicit_bin=cli_bin, settings_env=settings_env)
        if not cli_path:
            return {
                "session_id": "",
                "provider": provider_id,
                "kind": "auth",
                "status": "failed",
                "auth_url": "",
                "callback_url": "",
                "device_code": "",
                "needs_code_input": False,
                "message": "",
                "error": f"本机尚未安装 {spec['display_name']}，请先点击一键安装或手动指定路径。",
                "output_tail": "",
                "logged_in": False,
                "auth_detail": "未安装",
                "cli_path": "",
            }

        # Short-circuit if already logged in and caller didn't explicitly ask to switch accounts
        if not force_reauth:
            probe = probe_cli_auth_status(provider_id, cli_path)
            if probe.get("logged_in") is True:
                sid = f"auth_{uuid.uuid4().hex[:12]}"
                sess = CLIAuthSession(
                    session_id=sid,
                    provider=provider_id,
                    kind="auth",
                    cli_path=cli_path,
                    status="succeeded",
                    message=f"{spec['display_name']} 已处于登录状态，可直接使用。",
                    logged_in=True,
                    auth_detail=str(probe.get("auth_detail") or "已登录"),
                )
                with self._lock:
                    self._sessions[sid] = sess
                return sess.to_dict()

        self._cancel_active_for_provider(provider_id, "auth")

        if provider_id == "codex_cli":
            if method != "device_auth":
                _wait_for_port_free(1455, timeout=1.5)
            cmd = [cli_path, "login", "--device-auth"] if method == "device_auth" else [cli_path, "login"]
        elif provider_id == "claude_code":
            cmd = [cli_path, "auth", "login", "--claudeai"]
        elif provider_id == "agy_cli":
            cmd = [cli_path]
        elif provider_id == "gemini_cli":
            cmd = [cli_path]
        else:
            raise ValueError(f"Unsupported provider: {provider_id}")

        env = build_cli_subprocess_env(cli_path, provider_id, suppress_browser=True)
        master_fd, slave_fd = pty.openpty()
        _set_pty_winsize(slave_fd, rows=50, cols=2048)

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                env=env,
                close_fds=True,
                start_new_session=True,
            )
        except Exception as exc:
            os.close(master_fd)
            os.close(slave_fd)
            raise RuntimeError(f"启动 {spec['display_name']} 登录进程失败：{exc}") from exc
        os.close(slave_fd)

        sid = f"auth_{uuid.uuid4().hex[:12]}"
        sess = CLIAuthSession(
            session_id=sid,
            provider=provider_id,
            kind="auth",
            cli_path=cli_path,
            status="starting",
            message=f"正在拉起 {spec['display_name']} 验证界面...",
            _proc=proc,
            _pgid=proc.pid,
            _master_fd=master_fd,
        )
        with self._lock:
            self._sessions[sid] = sess

        worker = threading.Thread(
            target=self._watch_auth_session,
            args=(sess,),
            name=f"pf-auth-{provider_id}-{sid[-6:]}",
            daemon=True,
        )
        worker.start()

        # Wait briefly so the initial response already carries the OAuth URL / device code
        sess._ready_event.wait(timeout=4.0)
        return sess.to_dict()

    def _watch_auth_session(self, sess: CLIAuthSession) -> None:
        spec = CLI_PROVIDER_SPECS[sess.provider]
        auto_enter_sent = False
        last_probe_ts = 0.0
        max_lifetime_sec = 300.0  # 5 minutes max for user to finish OAuth
        deadline = time.time() + max_lifetime_sec
        tui_providers = {"agy_cli", "gemini_cli"}

        try:
            while not sess._stop_event.is_set() and time.time() < deadline:
                fd = sess._master_fd
                proc = sess._proc
                if fd is None or proc is None:
                    break

                try:
                    ready, _, _ = select.select([fd], [], [], 0.25)
                except (OSError, ValueError):
                    ready = []

                if ready:
                    try:
                        chunk = os.read(fd, 8192)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            chunk = b""
                        else:
                            raise
                    if chunk:
                        text = chunk.decode("utf-8", errors="replace")
                        with sess._lock:
                            sess.output = (sess.output + text)[-24000:]
                            clean = strip_ansi(sess.output)

                            # Auto-select option 1 (Google OAuth / Login with Google) in TUI selectors
                            if not auto_enter_sent and sess.provider in tui_providers:
                                low_clean = clean.lower()
                                if (
                                    "google oauth" in low_clean
                                    or "login with google" in low_clean
                                    or "select login method" in low_clean
                                ):
                                    auto_enter_sent = True
                                    try:
                                        time.sleep(0.15)
                                        os.write(fd, b"\r")
                                    except OSError:
                                        pass

                            url = _extract_auth_url(clean)
                            code = _extract_device_code(clean)
                            needs_code = _detect_needs_code_input(clean)

                            if url and (
                                not sess.auth_url
                                or (sess.status == "starting" and url.startswith(sess.auth_url) and len(url) > len(sess.auth_url))
                            ):
                                sess.auth_url = url
                                cb = _extract_local_callback_url(url)
                                if cb:
                                    sess.callback_url = cb
                            if code and not sess.device_code:
                                sess.device_code = code
                            if needs_code:
                                sess.needs_code_input = True

                            url_ready = bool(sess.auth_url) and _is_url_likely_terminated(clean, sess.auth_url)
                            if url_ready or sess.device_code:
                                if sess.needs_code_input:
                                    sess.status = "awaiting_code"
                                    sess.message = f"请在浏览器完成 {spec['display_name']} 授权，如页面显示授权码请粘贴到下方。"
                                else:
                                    sess.status = "awaiting_browser"
                                    sess.message = f"已拉起 {spec['display_name']} 授权页面，完成登录后将自动生效。"
                                sess.updated_at = time.time()
                                sess._ready_event.set()
                else:
                    # Flush a tentatively captured auth URL if no further bytes arrived within select timeout
                    with sess._lock:
                        if sess.status == "starting" and sess.auth_url:
                            if sess.needs_code_input:
                                sess.status = "awaiting_code"
                                sess.message = f"请在浏览器完成 {spec['display_name']} 授权，如页面显示授权码请粘贴到下方。"
                            else:
                                sess.status = "awaiting_browser"
                                sess.message = f"已拉起 {spec['display_name']} 授权页面，完成登录后将自动生效。"
                            sess.updated_at = time.time()
                            sess._ready_event.set()

                # Check if subprocess exited
                rc = proc.poll()
                if rc is not None:
                    # Drain any remaining buffered bytes
                    try:
                        while True:
                            r2, _, _ = select.select([fd], [], [], 0.05)
                            if not r2:
                                break
                            more = os.read(fd, 8192)
                            if not more:
                                break
                            with sess._lock:
                                sess.output = (sess.output + more.decode("utf-8", errors="replace"))[-24000:]
                    except OSError:
                        pass

                    probe = probe_cli_auth_status(sess.provider, sess.cli_path)
                    with sess._lock:
                        clean = strip_ansi(sess.output)
                        if not sess.auth_url:
                            sess.auth_url = _extract_auth_url(clean)
                            if sess.auth_url and not sess.callback_url:
                                sess.callback_url = _extract_local_callback_url(sess.auth_url)
                        if rc == 0 or probe.get("logged_in") is True:
                            sess.status = "succeeded"
                            sess.logged_in = True
                            sess.auth_detail = str(probe.get("auth_detail") or f"已登录 {spec['display_name']}")
                            sess.message = f"{spec['display_name']} 验证登录成功！"
                            sess.error = ""
                        elif sess._stop_event.is_set():
                            sess.status = "cancelled"
                            sess.message = "已取消验证"
                        else:
                            tail_lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
                            low_clean = clean.lower()
                            if (
                                sess.provider == "codex_cli"
                                and ("address already in use" in low_clean or "eaddrinuse" in low_clean or "port 1455" in low_clean)
                            ):
                                err_msg = "本地回调端口 1455 已被占用，请关闭其他 Codex 登录进程后重试，或改用「设备码登录」。"
                            else:
                                err_hint = tail_lines[-1][:240] if tail_lines else f"退出码 {rc}"
                                err_msg = f"{spec['display_name']} 登录未完成：{err_hint}"
                            sess.status = "failed"
                            sess.logged_in = False
                            sess.error = err_msg
                        sess.updated_at = time.time()
                        sess._ready_event.set()
                    return

                # For TUI CLIs (agy / gemini), poll auth status once OAuth URL was shown
                now = time.time()
                if sess.provider in tui_providers and sess.auth_url and now - last_probe_ts >= 2.5:
                    last_probe_ts = now
                    probe = probe_cli_auth_status(sess.provider, sess.cli_path)
                    if probe.get("logged_in") is True:
                        with sess._lock:
                            sess.status = "succeeded"
                            sess.logged_in = True
                            sess.auth_detail = str(probe.get("auth_detail") or f"已登录 {spec['display_name']}")
                            sess.message = f"{spec['display_name']} 验证登录成功！"
                            sess.error = ""
                            sess.updated_at = time.time()
                            sess._ready_event.set()
                        self._terminate_session(sess, mark_cancelled=False)
                        return

            # Timeout
            with sess._lock:
                if sess.status not in ("succeeded", "failed", "cancelled"):
                    sess.status = "failed"
                    sess.error = "验证超时（5 分钟内未完成授权），请重试。"
                    sess.updated_at = time.time()
                    sess._ready_event.set()
        except Exception as exc:
            logger.warning("CLI auth watcher error for %s: %s", sess.provider, exc)
            with sess._lock:
                if sess.status not in ("succeeded", "cancelled"):
                    sess.status = "failed"
                    sess.error = f"验证进程异常：{str(exc)[:240]}"
                    sess.updated_at = time.time()
                    sess._ready_event.set()
        finally:
            self._terminate_session(sess, mark_cancelled=False)
            sess._ready_event.set()

    def start_install(
        self,
        provider_id: str,
        *,
        settings_env: Any | None = None,
    ) -> dict[str, Any]:
        """Install a missing npm-distributed CLI tool in the background and track progress."""
        self._cleanup_old_sessions()
        if provider_id not in CLI_PROVIDER_SPECS:
            raise ValueError(f"不支持自动安装的提供商: {provider_id}")

        spec = CLI_PROVIDER_SPECS[provider_id]
        existing = find_cli_binary(provider_id, settings_env=settings_env)
        if existing:
            sid = f"inst_{uuid.uuid4().hex[:12]}"
            sess = CLIAuthSession(
                session_id=sid,
                provider=provider_id,
                kind="install",
                cli_path=existing,
                status="succeeded",
                message=f"{spec['display_name']} 已安装就绪。",
            )
            with self._lock:
                self._sessions[sid] = sess
            return sess.to_dict()

        npm_pkg = spec.get("npm_pkg") or ""
        if not npm_pkg:
            raise ValueError(f"{spec['display_name']} 暂不支持一键安装，请按官方文档手动安装。")

        npm_bin = find_executable("npm")
        if not npm_bin:
            raise RuntimeError(
                f"本机未检测到 npm，无法自动安装 {spec['display_name']}。"
                f"请先安装 Node.js 18+，再执行 `{spec['install_cmd']}`。"
            )

        self._cancel_active_for_provider(provider_id, "install")
        env = build_cli_subprocess_env(npm_bin, provider_id)
        cmd = [npm_bin, "install", "-g", npm_pkg]

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
                start_new_session=True,
            )
        except Exception as exc:
            raise RuntimeError(f"启动 npm 安装失败：{exc}") from exc

        sid = f"inst_{uuid.uuid4().hex[:12]}"
        sess = CLIAuthSession(
            session_id=sid,
            provider=provider_id,
            kind="install",
            status="installing",
            message=f"正在安装 {spec['display_name']} ({npm_pkg})...",
            _proc=proc,
            _pgid=proc.pid,
        )
        with self._lock:
            self._sessions[sid] = sess

        worker = threading.Thread(
            target=self._watch_install_session,
            args=(sess, settings_env),
            name=f"pf-install-{provider_id}-{sid[-6:]}",
            daemon=True,
        )
        worker.start()
        return sess.to_dict()

    def _watch_install_session(self, sess: CLIAuthSession, settings_env: Any | None) -> None:
        spec = CLI_PROVIDER_SPECS[sess.provider]
        proc = sess._proc
        if proc is None:
            return
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    with sess._lock:
                        sess.output = (sess.output + line)[-16000:]
                        sess.updated_at = time.time()
            rc = proc.wait(timeout=180)
            cli_path = find_cli_binary(sess.provider, settings_env=settings_env) or ""
            with sess._lock:
                if rc == 0 and cli_path:
                    sess.status = "succeeded"
                    sess.cli_path = cli_path
                    sess.message = f"{spec['display_name']} 安装完成，正在拉起登录验证..."
                    sess.error = ""
                else:
                    clean = strip_ansi(sess.output)
                    tail = [ln.strip() for ln in clean.splitlines() if ln.strip()]
                    hint = tail[-1][:240] if tail else f"npm 退出码 {rc}"
                    sess.status = "failed"
                    sess.error = f"安装 {spec['display_name']} 失败：{hint}"
                sess.updated_at = time.time()
        except Exception as exc:
            with sess._lock:
                sess.status = "failed"
                sess.error = f"安装过程异常：{str(exc)[:240]}"
                sess.updated_at = time.time()
        finally:
            self._terminate_session(sess, mark_cancelled=False)
