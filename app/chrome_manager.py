"""Chrome discovery, CDP resolution, and dedicated profile lifecycle management."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from app.config_store import DATA_DIR
from app.models import ChromeStatusResponse


DEDICATED_PROFILE_DIR = DATA_DIR / "chrome_profile"
EXTRA_PROFILES_DIR = DATA_DIR / "chrome_profiles"
_CDP_PORT_FILE = ".cdp_port"
_REMOTE_PORT_RE = re.compile(r"--remote-debugging-port=(\d+)")


def get_profile_chrome_dir(profile_id: str, index: int) -> Path:
    """Return an isolated Chrome user-data-dir for a given intern slot.

    Slot 0 reuses the primary dedicated profile so an existing sign-in is preserved;
    additional slots get separate directories so each can hold its own Google account.
    """
    if index == 0:
        return DEDICATED_PROFILE_DIR
    safe_id = re.sub(r"[^a-zA-Z0-9._-]+", "_", profile_id).strip("_") or f"slot_{index + 1}"
    return EXTRA_PROFILES_DIR / safe_id


def find_chrome_executable(custom_path: str = "") -> str | None:
    """Locate the installed Google Chrome binary on Windows or PATH."""
    candidates: list[Path] = []
    if custom_path.strip():
        candidates.append(Path(custom_path.strip()))

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")

    candidates.extend(
        [
            Path(program_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(program_files_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
    )

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    which_chrome = shutil.which("chrome") or shutil.which("google-chrome")
    return which_chrome


def get_running_chrome_user_data_dir() -> Path:
    """Return the default Google Chrome User Data directory on Windows."""
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        return Path(local_app_data) / "Google" / "Chrome" / "User Data"
    return Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "User Data"


def read_devtools_active_port(user_data_dir: Path) -> tuple[int, str] | None:
    """Parse DevToolsActivePort file into (port, ws_path) if present and valid."""
    port_file = user_data_dir / "DevToolsActivePort"
    if not port_file.is_file():
        return None
    try:
        lines = [line.strip() for line in port_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        if len(lines) < 2:
            return None
        port = int(lines[0])
        ws_path = lines[1]
        if not ws_path.startswith("/"):
            ws_path = "/" + ws_path
        return port, ws_path
    except (OSError, ValueError):
        return None


def _read_saved_cdp_port(user_data_dir: Path) -> int | None:
    """Read our persisted .cdp_port hint if present."""
    port_file = user_data_dir / _CDP_PORT_FILE
    if not port_file.is_file():
        return None
    try:
        val = int(port_file.read_text(encoding="utf-8").strip())
        return val if 1 <= val <= 65535 else None
    except (OSError, ValueError):
        return None


def _write_saved_cdp_port(user_data_dir: Path, port: int) -> None:
    """Persist the debugging port launched for a dedicated Chrome profile."""
    try:
        (user_data_dir / _CDP_PORT_FILE).write_text(str(port), encoding="utf-8")
    except OSError:
        pass


def _find_running_port_for_profile(user_data_dir: Path) -> int | None:
    """Inspect running chrome.exe command lines on Windows to recover an open dedicated port."""
    if os.name != "nt":
        return None
    norm_dir = str(user_data_dir).lower()
    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | Select-Object -ExpandProperty CommandLine",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        for line in (proc.stdout or "").splitlines():
            if norm_dir not in line.lower():
                continue
            m = _REMOTE_PORT_RE.search(line)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return None


def _is_tcp_open(host: str, port: int, timeout: float = 0.4) -> bool:
    """Check whether a local TCP port is actively accepting connections."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _probe_cdp_http(port: int, timeout: float = 0.6) -> str | None:
    """Query /json/version on a CDP port and return webSocketDebuggerUrl if available."""
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            ws_url = payload.get("webSocketDebuggerUrl")
            if isinstance(ws_url, str) and ws_url.startswith("ws://"):
                return ws_url
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None
    return None


def resolve_cdp_endpoint(user_data_dir: Path, fallback_port: int | None = None) -> str | None:
    """Resolve an active CDP WebSocket endpoint for a Chrome profile directory."""
    parsed = read_devtools_active_port(user_data_dir)
    if parsed:
        port, ws_path = parsed
        ws_from_http = _probe_cdp_http(port)
        if ws_from_http:
            return ws_from_http
        if _is_tcp_open("127.0.0.1", port):
            return f"ws://127.0.0.1:{port}{ws_path}"

    candidate_ports: list[int] = []
    saved_port = _read_saved_cdp_port(user_data_dir)
    if saved_port:
        candidate_ports.append(saved_port)
    if fallback_port and fallback_port not in candidate_ports:
        candidate_ports.append(fallback_port)

    for candidate in candidate_ports:
        if _is_tcp_open("127.0.0.1", candidate):
            ws_from_http = _probe_cdp_http(candidate)
            if ws_from_http:
                return ws_from_http
            return f"http://127.0.0.1:{candidate}"

    # Last-resort recovery if Chrome 158 didn't write DevToolsActivePort and .cdp_port wasn't saved.
    if fallback_port is None and (user_data_dir / "lockfile").exists():
        process_port = _find_running_port_for_profile(user_data_dir)
        if process_port and _is_tcp_open("127.0.0.1", process_port):
            _write_saved_cdp_port(user_data_dir, process_port)
            ws_from_http = _probe_cdp_http(process_port)
            if ws_from_http:
                return ws_from_http
            return f"http://127.0.0.1:{process_port}"

    return None


def _pick_free_port() -> int:
    """Ask the OS for an available localhost TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def launch_dedicated_chrome(
    chrome_executable: str,
    profile_dir: Path = DEDICATED_PROFILE_DIR,
    startup_timeout_s: float = 12.0,
) -> str:
    """Launch a real detached Chrome instance on a dedicated profile and return its CDP endpoint."""
    existing = resolve_cdp_endpoint(profile_dir)
    if existing:
        return existing

    profile_dir.mkdir(parents=True, exist_ok=True)
    port = _pick_free_port()
    _write_saved_cdp_port(profile_dir, port)

    cmd = [
        chrome_executable,
        f"--user-data-dir={profile_dir}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        "about:blank",
    ]

    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )

    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )

    deadline = time.monotonic() + startup_timeout_s
    while time.monotonic() < deadline:
        endpoint = resolve_cdp_endpoint(profile_dir, fallback_port=port)
        if endpoint:
            return endpoint
        time.sleep(0.25)

    raise RuntimeError(
        f"Launched Chrome with dedicated profile at {profile_dir}, "
        f"but CDP did not become ready within {startup_timeout_s:.0f}s."
    )


def get_chrome_status(custom_chrome_path: str = "") -> ChromeStatusResponse:
    """Inspect whether running Chrome and/or dedicated App Chrome are ready."""
    chrome_exe = find_chrome_executable(custom_chrome_path)
    running_dir = get_running_chrome_user_data_dir()
    running_endpoint = resolve_cdp_endpoint(running_dir, fallback_port=9222)

    dedicated_endpoint = resolve_cdp_endpoint(DEDICATED_PROFILE_DIR)
    dedicated_signed_in_hint = (DEDICATED_PROFILE_DIR / "Default" / "Preferences").is_file()

    return ChromeStatusResponse(
        chrome_executable=chrome_exe,
        running_chrome_cdp_ready=running_endpoint is not None,
        running_chrome_endpoint=running_endpoint,
        dedicated_profile_dir=str(DEDICATED_PROFILE_DIR),
        dedicated_chrome_cdp_ready=dedicated_endpoint is not None,
        dedicated_chrome_signed_in_hint=dedicated_signed_in_hint,
    )
