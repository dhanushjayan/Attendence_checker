"""Live public HTTPS tunnel management and dashboard passcode authentication."""

from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values

from app.config_store import BASE_DIR


DEFAULT_ENV_PATH = BASE_DIR / ".env"
DEFAULT_TUNNEL_STATE_PATH = BASE_DIR / "data" / "tunnel_state.json"
DEFAULT_TUNNEL_LOG_PATH = BASE_DIR / "data" / "tunnel.log"
SESSION_COOKIE_NAME = "attendance_session"

_PASSCODE_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "0.0.0.0"}


def _read_env_dict(env_path: Path) -> dict[str, str]:
    if not env_path.is_file():
        return {}
    raw = dotenv_values(env_path)
    return {k: str(v) for k, v in raw.items() if v is not None}


def _write_env_updates(updates: dict[str, str | None], env_path: Path) -> None:
    existing = _read_env_dict(env_path)
    for key, value in updates.items():
        if value is None or value == "":
            existing.pop(key, None)
        else:
            existing[key] = value
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Local credentials & live dashboard settings (ignored by git)",
        *(f"{k}={v}" for k, v in existing.items()),
    ]
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_dashboard_passcode(
    env_path: Path | None = None,
    *,
    check_process_env: bool = True,
) -> str:
    """Return the configured dashboard passcode from process env or local .env."""
    if check_process_env:
        env_val = os.environ.get("DASHBOARD_PASSCODE", "").strip()
        if env_val:
            return env_val
    target = env_path or DEFAULT_ENV_PATH
    return _read_env_dict(target).get("DASHBOARD_PASSCODE", "").strip()


def save_dashboard_passcode(passcode: str, env_path: Path | None = None) -> str:
    """Persist or clear DASHBOARD_PASSCODE inside local .env."""
    cleaned = passcode.strip()
    target = env_path or DEFAULT_ENV_PATH
    _write_env_updates({"DASHBOARD_PASSCODE": cleaned or None}, target)
    return cleaned


def generate_passcode(length: int = 10) -> str:
    """Generate a readable cryptographic passcode for public dashboard protection."""
    return "".join(secrets.choice(_PASSCODE_ALPHABET) for _ in range(length))


def ensure_dashboard_passcode(env_path: Path | None = None) -> str:
    """Return existing dashboard passcode or create and store a fresh one in .env."""
    target = env_path or DEFAULT_ENV_PATH
    existing = load_dashboard_passcode(target)
    if existing:
        return existing
    created = generate_passcode()
    save_dashboard_passcode(created, target)
    return created


def make_session_token(passcode: str) -> str:
    """Derive a session cookie digest bound to the active dashboard passcode."""
    return hmac.new(
        passcode.encode("utf-8"),
        b"attendance-dashboard-session-v1",
        hashlib.sha256,
    ).hexdigest()


def verify_passcode_or_cookie(
    passcode: str,
    provided_header: str = "",
    session_cookie: str = "",
) -> bool:
    """Verify request header or session cookie when passcode lock is enabled."""
    if not passcode:
        return True
    header_clean = (provided_header or "").strip()
    if header_clean and hmac.compare_digest(header_clean, passcode):
        return True
    cookie_clean = (session_cookie or "").strip()
    if cookie_clean:
        expected_cookie = make_session_token(passcode)
        if hmac.compare_digest(cookie_clean, expected_cookie):
            return True
    return False


def _is_pid_running(pid: int) -> bool:
    """Return True if a process ID is currently alive on Windows or POSIX."""
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def find_cloudflared_executable() -> str | None:
    """Locate cloudflared binary in workspace data/bin, PATH, or Windows install locations."""
    local_bin = BASE_DIR / "data" / "bin" / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    if local_bin.is_file():
        return str(local_bin)

    for name in ("cloudflared", "cloudflared.exe"):
        found = shutil.which(name)
        if found:
            return found

    if os.name != "nt":
        return None

    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "cloudflared" / "cloudflared.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "cloudflared" / "cloudflared.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "cloudflared.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    winget_pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if winget_pkgs.is_dir():
        for match in winget_pkgs.glob("Cloudflare.cloudflared*"):
            for exe in match.rglob("cloudflared.exe"):
                if exe.is_file():
                    return str(exe)
    return None


def load_tunnel_state(state_path: Path | None = None) -> dict:
    """Read persisted live tunnel metadata JSON if present."""
    target = state_path or DEFAULT_TUNNEL_STATE_PATH
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_active_tunnel(state_path: Path | None = None, port: int | None = None) -> dict | None:
    """Return active tunnel info dict if its process is still alive (and matches port if given)."""
    target = state_path or DEFAULT_TUNNEL_STATE_PATH
    state = load_tunnel_state(target)
    url = str(state.get("url") or "").strip()
    pid = int(state.get("pid") or 0)
    state_port = int(state.get("port") or 0)
    if not url or pid <= 0:
        return None
    if not _is_pid_running(pid):
        return None
    if port is not None and state_port != port:
        return None
    return state


def resolve_public_base_url(
    request_base_url: str,
    *,
    local_port: int | None = None,
    env_path: Path | None = None,
    state_path: Path | None = None,
    forwarded_proto: str = "",
    forwarded_host: str = "",
    check_process_env: bool = True,
) -> str:
    """Choose the best public HTTPS URL (or fall back to local base_url) for Gmail links."""
    if check_process_env:
        explicit = os.environ.get("PUBLIC_BASE_URL", "").strip()
        if explicit:
            return explicit.rstrip("/")

    target_env = env_path or DEFAULT_ENV_PATH
    env_url = _read_env_dict(target_env).get("PUBLIC_BASE_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")

    fwd_host = (forwarded_host or "").split(",")[0].strip()
    if fwd_host:
        hostname = fwd_host.split(":", 1)[0].strip("[]").lower()
        if hostname not in _LOCAL_HOSTS:
            proto = (forwarded_proto or "").split(",")[0].strip()
            if not proto:
                proto = "https" if hostname.endswith(".trycloudflare.com") else "http"
            return f"{proto}://{fwd_host}".rstrip("/")

    parsed = urlparse(request_base_url or "")
    req_host = (parsed.hostname or "").lower()
    if req_host and req_host not in _LOCAL_HOSTS:
        proto = (forwarded_proto or "").split(",")[0].strip().lower()
        if proto in {"http", "https"} and parsed.netloc:
            return f"{proto}://{parsed.netloc}".rstrip("/")
        return request_base_url.rstrip("/")

    active = get_active_tunnel(state_path=state_path, port=local_port)
    if active and active.get("url"):
        return str(active["url"]).rstrip("/")

    return (request_base_url or f"http://127.0.0.1:{local_port or 8765}").rstrip("/")


def stop_cloudflare_tunnel(state_path: Path | None = None) -> dict:
    """Terminate the active cloudflared quick tunnel process if running."""
    target = state_path or DEFAULT_TUNNEL_STATE_PATH
    state = load_tunnel_state(target)
    pid = int(state.get("pid") or 0)
    stopped = False
    if pid > 0 and _is_pid_running(pid):
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            else:
                os.kill(pid, 15)
            stopped = True
        except Exception:
            pass
    if target.is_file():
        try:
            target.unlink()
        except Exception:
            pass
    return {"running": False, "stopped": stopped, "url": "", "port": None}


def start_cloudflare_tunnel(
    port: int = 8765,
    *,
    state_path: Path | None = None,
    log_path: Path | None = None,
    wait_timeout_s: float = 25.0,
) -> dict:
    """Start a Cloudflare Quick Tunnel pointing to http://127.0.0.1:<port>."""
    target_state = state_path or DEFAULT_TUNNEL_STATE_PATH
    target_log = log_path or DEFAULT_TUNNEL_LOG_PATH

    existing = get_active_tunnel(target_state, port=port)
    if existing:
        return {
            "running": True,
            "already_running": True,
            **existing,
        }

    # Stop any tunnel pointing at an older port before spawning a new one.
    stop_cloudflare_tunnel(target_state)

    exe = find_cloudflared_executable()
    if not exe:
        raise RuntimeError(
            "cloudflared is not installed. Run: winget install --id Cloudflare.cloudflared -e"
        )

    target_state.parent.mkdir(parents=True, exist_ok=True)
    target_log.parent.mkdir(parents=True, exist_ok=True)
    target_log.write_text("", encoding="utf-8")

    popen_kwargs: dict = {
        "stdout": target_log.open("w", encoding="utf-8", errors="replace"),
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )

    proc = subprocess.Popen(
        [exe, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
        **popen_kwargs,
    )

    deadline = time.monotonic() + wait_timeout_s
    tunnel_url = ""
    while time.monotonic() < deadline:
        if target_log.is_file():
            text = target_log.read_text(encoding="utf-8", errors="replace")
            match = _TRYCLOUDFLARE_RE.search(text)
            if match:
                tunnel_url = match.group(0).rstrip("/")
                break
        if proc.poll() is not None:
            break
        time.sleep(0.35)

    try:
        popen_kwargs["stdout"].close()
    except Exception:
        pass

    if not tunnel_url:
        try:
            proc.terminate()
        except Exception:
            pass
        snippet = (
            target_log.read_text(encoding="utf-8", errors="replace")[-500:]
            if target_log.is_file()
            else ""
        )
        raise RuntimeError(f"Cloudflare Tunnel did not produce a live URL. Log: {snippet}")

    info = {
        "url": tunnel_url,
        "port": port,
        "pid": proc.pid,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "cloudflared": exe,
    }
    target_state.write_text(json.dumps(info, indent=2), encoding="utf-8")
    return {"running": True, "already_running": False, **info}
