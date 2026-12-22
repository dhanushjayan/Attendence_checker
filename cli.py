"""CLI entrypoint to launch the Attendance Dashboard, manage schedule, or run autofill."""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import threading
import time
import webbrowser

import uvicorn

from app.config_store import ConfigStore
from app.form_filler import run_attendance_fill
from app.live_host import (
    ensure_dashboard_passcode,
    load_dashboard_passcode,
    start_cloudflare_tunnel,
    stop_cloudflare_tunnel,
)
from app.models import (
    BrowserMode,
    DateFormatMode,
    RunStateSnapshot,
    WindowLayout,
    WorkflowMode,
    normalize_schedule_time,
    resolve_date_value,
)
from app.notifier import send_gmail_notification
from app.scheduler import (
    get_windows_schedule_status,
    install_windows_schedule,
    remove_windows_schedule,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Automated Internship Attendance Form Filler (never auto-submits)."
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Start the local web dashboard instead of filling immediately.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Dashboard bind host.")
    parser.add_argument("--port", type=int, default=8765, help="Dashboard port.")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="When --serve is used, do not auto-open the dashboard in browser.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="When --serve is used, also start a passcode-protected Cloudflare Quick Tunnel HTTPS URL.",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Explicit date string to fill (overrides date-format, e.g. 17/12/2026).",
    )
    parser.add_argument(
        "--date-format",
        choices=["DD/MM/YYYY", "YYYY-MM-DD", "DD-MM-YYYY", "custom", "blank"],
        default=None,
        help="Date format preset.",
    )
    parser.add_argument(
        "--blank-date",
        action="store_true",
        help="Leave the Date field empty.",
    )
    parser.add_argument(
        "--mode",
        choices=["auto", "running", "dedicated"],
        default=None,
        help="Chrome connection mode.",
    )
    parser.add_argument(
        "--workflow",
        choices=["sequential", "simultaneous_profiles", "simultaneous_shared"],
        default=None,
        help="Workflow mode: sequential (recommended for 1 Google account) or simultaneous.",
    )
    parser.add_argument(
        "--layout",
        choices=["side_by_side", "tabs"],
        default=None,
        help="Open simultaneous forms as side-by-side Chrome windows or tabs.",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        default=None,
        help="Optional profile IDs to fill (e.g. person-1).",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="In sequential mode, fill only the first profile and exit without waiting for Submit.",
    )
    parser.add_argument(
        "--notify",
        action="store_true",
        help="Send Gmail notifications when Form 1 is ready and when forms finish submitting.",
    )
    parser.add_argument(
        "--email-approval",
        action="store_true",
        help="Fill Form 1, host local /approve server, send Gmail Submit button, and auto-submit both forms on click.",
    )
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="Send a test Gmail notification to configured recipients and exit.",
    )
    parser.add_argument(
        "--install-schedule",
        nargs="?",
        const="11:00",
        default=None,
        metavar="HH:MM",
        help="Install daily Windows Task Scheduler job (default 11:00).",
    )
    parser.add_argument(
        "--remove-schedule",
        action="store_true",
        help="Remove the daily Windows Task Scheduler job.",
    )
    parser.add_argument(
        "--schedule-status",
        action="store_true",
        help="Show Windows Task Scheduler status and exit.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output fill run report as JSON.",
    )
    return parser.parse_args()


def find_available_port(host: str, preferred_port: int, max_tries: int = 20) -> int:
    """Return preferred_port if bindable, otherwise step up to an available local port."""
    for offset in range(max_tries):
        candidate = preferred_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, candidate))
                return candidate
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def _open_dashboard_later(url: str) -> None:
    time.sleep(0.9)
    webbrowser.open(url)


def main() -> int:
    args = _parse_args()
    store = ConfigStore()
    cfg = store.load()

    if args.schedule_status:
        status = get_windows_schedule_status(fallback_time=cfg.notifications.schedule_time)
        print(json.dumps(status.model_dump(), indent=2) if args.json else status.message)
        return 0 if status.supported else 1

    if args.install_schedule is not None:
        hhmm = normalize_schedule_time(args.install_schedule)
        cfg.notifications.schedule_time = hhmm
        store.save(cfg)
        status = install_windows_schedule(time_hhmm=hhmm)
        print(json.dumps(status.model_dump(), indent=2) if args.json else status.message)
        return 0 if status.installed else 1

    if args.remove_schedule:
        status = remove_windows_schedule()
        print(json.dumps(status.model_dump(), indent=2) if args.json else status.message)
        return 0

    if args.test_email:
        date_value = resolve_date_value(cfg.date_format, cfg.custom_date)
        profiles = [p for p in cfg.profiles if p.enabled] or cfg.profiles
        res = send_gmail_notification(cfg, profiles, date_value, stage="test")
        print(res.message)
        return 0 if res.ok else 1

    if args.serve:
        chosen_port = find_available_port(args.host, args.port)
        dashboard_url = f"http://{args.host}:{chosen_port}/"
        if chosen_port != args.port:
            print(f"Port {args.port} is busy; starting dashboard on {dashboard_url}")
        tunnel_started = False
        if args.live:
            passcode = ensure_dashboard_passcode()
            info = start_cloudflare_tunnel(port=chosen_port)
            tunnel_started = True
            print(f"Live HTTPS URL: {info['url']}", flush=True)
            print(f"Dashboard Passcode: {passcode}", flush=True)
        if not args.no_browser:
            threading.Thread(
                target=_open_dashboard_later,
                args=(dashboard_url,),
                daemon=True,
            ).start()
        try:
            uvicorn.run("app.main:app", host=args.host, port=chosen_port, log_level="info")
        finally:
            if tunnel_started:
                stop_cloudflare_tunnel()
        return 0

    if args.email_approval:
        import urllib.request
        from app.form_filler import AttendanceRunManager
        from app.main import create_app

        passcode = load_dashboard_passcode()
        auth_headers = {"X-Dashboard-Passcode": passcode} if passcode else {}

        # Reuse an already-running idle dashboard server (e.g. live tunneled port 8765) when possible.
        reused_base = ""
        candidate_base = f"http://{args.host}:{args.port}"
        try:
            with urllib.request.urlopen(f"{candidate_base}/api/health", timeout=2) as h_resp:
                if h_resp.status == 200:
                    run_req = urllib.request.Request(
                        f"{candidate_base}/api/run",
                        headers=auth_headers,
                        method="GET",
                    )
                    with urllib.request.urlopen(run_req, timeout=3) as r_resp:
                        existing_snap = json.loads(r_resp.read().decode("utf-8"))
                    if existing_snap.get("state") not in {
                        "starting",
                        "waiting_for_submit",
                        "waiting_for_email_approval",
                        "submitting",
                        "advancing",
                        "needs_login",
                    }:
                        reused_base = candidate_base
        except Exception:
            reused_base = ""

        server = None
        if reused_base:
            base_url = reused_base
        else:
            chosen_port = find_available_port(args.host, args.port)
            manager = AttendanceRunManager()
            app = create_app(store=store, run_manager=manager)
            uv_cfg = uvicorn.Config(app, host=args.host, port=chosen_port, log_level="warning")
            server = uvicorn.Server(uv_cfg)
            threading.Thread(target=server.run, daemon=True).start()
            for _ in range(40):
                if server.started:
                    break
                time.sleep(0.1)
            base_url = f"http://{args.host}:{chosen_port}"

        payload = json.dumps({"require_email_approval": True, "send_notifications": True}).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/api/run/start",
            data=payload,
            headers={"Content-Type": "application/json", **auth_headers},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            snap = json.loads(resp.read().decode("utf-8"))
        print(f"Summary: {snap.get('summary')}", flush=True)
        if snap.get("approval_url"):
            print(f"Approval URL: {snap['approval_url']}", flush=True)
        try:
            while True:
                poll_req = urllib.request.Request(
                    f"{base_url}/api/run",
                    headers=auth_headers,
                    method="GET",
                )
                with urllib.request.urlopen(poll_req, timeout=10) as poll:
                    cur = json.loads(poll.read().decode("utf-8"))
                if cur.get("state") in ("completed", "cancelled", "error"):
                    print(f"Finished: {cur.get('summary')}", flush=True)
                    return 0 if cur.get("state") == "completed" else 1
                time.sleep(1.0)
        finally:
            if server is not None:
                server.should_exit = True

    date_format: DateFormatMode = args.date_format or cfg.date_format
    custom_date = cfg.custom_date
    if args.blank_date:
        date_format = "blank"
    elif args.date is not None:
        date_format = "custom"
        custom_date = args.date

    date_value = resolve_date_value(date_format, custom_date)
    mode: BrowserMode = args.mode or cfg.browser_mode
    layout: WindowLayout = args.layout or cfg.layout
    workflow: WorkflowMode = args.workflow or cfg.workflow_mode

    if args.only:
        wanted = set(args.only)
        profiles = [p for p in cfg.profiles if p.id in wanted]
    else:
        profiles = [p for p in cfg.profiles if p.enabled]

    sent_stages: set[str] = set()

    def _on_state_change(snap: RunStateSnapshot) -> None:
        if not args.notify:
            return
        if snap.state == "waiting_for_submit" and snap.active_index == 0 and "ready" not in sent_stages:
            sent_stages.add("ready")
            note_res = send_gmail_notification(cfg, profiles, date_value, stage="ready")
            print(f"[Email] {note_res.message}", flush=True)
        elif snap.state == "completed" and "submitted" not in sent_stages:
            sent_stages.add("submitted")
            note_res = send_gmail_notification(cfg, profiles, date_value, stage="submitted")
            print(f"[Email] {note_res.message}", flush=True)

    result = asyncio.run(
        run_attendance_fill(
            config=cfg,
            profiles=profiles,
            date_value=date_value,
            browser_mode=mode,
            layout=layout,
            workflow_mode=workflow,
            wait_for_submissions=(workflow == "sequential" and not args.no_wait),
            on_state_change=_on_state_change,
        )
    )

    if args.json:
        print(json.dumps(result.model_dump(), indent=2))
    else:
        print(f"Summary: {result.summary}")
        print(
            f"Workflow: {result.workflow_used} | Mode: {result.mode_used} | "
            f"Layout: {result.layout_used} | Date: {result.date_used or '(blank)'}"
        )
        for item in result.results:
            print(f"  - [{item.status.upper()}] {item.person_name} ({item.register_number}): {item.message}")
            for field in item.fields:
                mark = "OK" if field.ok else "MISMATCH"
                print(f"      {field.label}: {field.actual!r} [{mark}]")

    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
