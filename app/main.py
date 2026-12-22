"""FastAPI application serving the Attendance Launcher dashboard and automation API."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.chrome_manager import get_chrome_status
from app.config_store import BASE_DIR, ConfigStore
from app.form_filler import AttendanceRunManager, run_attendance_fill
from app.live_host import (
    DEFAULT_ENV_PATH,
    DEFAULT_TUNNEL_STATE_PATH,
    SESSION_COOKIE_NAME,
    ensure_dashboard_passcode,
    find_cloudflared_executable,
    generate_passcode,
    get_active_tunnel,
    load_dashboard_passcode,
    make_session_token,
    resolve_public_base_url,
    save_dashboard_passcode,
    start_cloudflare_tunnel,
    stop_cloudflare_tunnel,
    verify_passcode_or_cookie,
)
from app.models import (
    AppConfig,
    BrowserMode,
    ChromeStatusResponse,
    FillRequest,
    NotificationCredentialsPayload,
    NotificationResult,
    PersonProfile,
    RunResponse,
    RunStateSnapshot,
    WindowLayout,
    WindowsScheduleStatus,
    WorkflowMode,
    normalize_schedule_time,
    resolve_date_value,
)
from app.notifier import load_smtp_credentials, save_smtp_credentials, send_gmail_notification
from app.scheduler import (
    get_windows_schedule_status,
    install_windows_schedule,
    remove_windows_schedule,
)


STATIC_DIR = BASE_DIR / "static"

FillRunner = Callable[
    [AppConfig, list[PersonProfile], str, BrowserMode, WindowLayout, WorkflowMode],
    Awaitable[RunResponse],
]


async def _default_fill_runner(
    config: AppConfig,
    profiles: list[PersonProfile],
    date_value: str,
    browser_mode: BrowserMode,
    layout: WindowLayout,
    workflow_mode: WorkflowMode,
) -> RunResponse:
    return await run_attendance_fill(
        config=config,
        profiles=profiles,
        date_value=date_value,
        browser_mode=browser_mode,
        layout=layout,
        workflow_mode=workflow_mode,
        wait_for_submissions=False,
    )


def create_app(
    store: ConfigStore | None = None,
    fill_runner: FillRunner | None = None,
    run_manager: AttendanceRunManager | None = None,
    env_path: Path | None = None,
    tunnel_state_path: Path | None = None,
) -> FastAPI:
    """Create and configure the FastAPI instance."""
    config_store = store or ConfigStore()
    runner = fill_runner or _default_fill_runner
    manager = run_manager or AttendanceRunManager()

    default_cfg_path = BASE_DIR / "data" / "config.json"
    is_default_store = config_store.path.resolve() == default_cfg_path.resolve()
    resolved_env_path = env_path or (
        DEFAULT_ENV_PATH if is_default_store else config_store.path.parent / ".env"
    )
    resolved_tunnel_state_path = tunnel_state_path or (
        DEFAULT_TUNNEL_STATE_PATH
        if is_default_store
        else config_store.path.parent / "tunnel_state.json"
    )
    resolved_tunnel_log_path = resolved_tunnel_state_path.parent / "tunnel.log"

    @asynccontextmanager
    async def _lifespan(_: FastAPI):
        try:
            yield
        finally:
            await manager.cancel()

    app = FastAPI(
        title="Internship Attendance Auto-Filler",
        description="Opens and fills daily Google Form attendance sheets.",
        version="2.3.0",
        lifespan=_lifespan,
    )

    def _current_passcode() -> str:
        return load_dashboard_passcode(resolved_env_path, check_process_env=True)

    def _is_https_request(request: Request) -> bool:
        fwd_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        return request.url.scheme == "https" or fwd_proto == "https"

    def _set_session_cookie(response: Response, passcode: str, request: Request) -> None:
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=make_session_token(passcode),
            httponly=True,
            samesite="lax",
            secure=_is_https_request(request),
            max_age=7 * 24 * 60 * 60,
            path="/",
        )

    @app.middleware("http")
    async def _passcode_auth_middleware(request: Request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)

        path = request.url.path
        public_paths = {
            "/",
            "/api/health",
            "/api/auth/status",
            "/api/auth/login",
            "/api/auth/logout",
            "/approve",
            "/api/run/approve",
        }
        if path in public_paths or path.startswith("/static/"):
            return await call_next(request)

        passcode = _current_passcode()
        if not passcode:
            return await call_next(request)

        if path == "/api/run" and request.method == "GET":
            token = request.query_params.get("token", "")
            if manager.is_valid_status_token(token):
                return await call_next(request)

        provided_header = request.headers.get("x-dashboard-passcode", "")
        session_cookie = request.cookies.get(SESSION_COOKIE_NAME, "")
        if verify_passcode_or_cookie(passcode, provided_header, session_cookie):
            return await call_next(request)

        return JSONResponse(status_code=401, content={"detail": "Dashboard passcode required."})

    @app.get("/api/auth/status")
    def get_auth_status(request: Request) -> dict:
        passcode = _current_passcode()
        if not passcode:
            return {"passcode_enabled": False, "authenticated": True, "locked": False}
        authed = verify_passcode_or_cookie(
            passcode,
            request.headers.get("x-dashboard-passcode", ""),
            request.cookies.get(SESSION_COOKIE_NAME, ""),
        )
        return {"passcode_enabled": True, "authenticated": authed, "locked": not authed}

    @app.post("/api/auth/login")
    def login_dashboard(
        request: Request,
        response: Response,
        payload: dict[str, str] = Body(default={}),
    ) -> dict:
        passcode = _current_passcode()
        if not passcode:
            return {"authenticated": True, "passcode_enabled": False}
        supplied = str((payload or {}).get("passcode") or "").strip()
        if not verify_passcode_or_cookie(passcode, provided_header=supplied):
            raise HTTPException(status_code=401, detail="Incorrect passcode.")
        _set_session_cookie(response, passcode, request)
        return {"authenticated": True, "passcode_enabled": True}

    @app.post("/api/auth/logout")
    def logout_dashboard(response: Response) -> dict:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"authenticated": False}

    @app.get("/api/live-host")
    def get_live_host_status(request: Request) -> dict:
        passcode = _current_passcode()
        port = request.url.port or 8765
        active = get_active_tunnel(resolved_tunnel_state_path)
        return {
            "cloudflared_installed": bool(find_cloudflared_executable()),
            "tunnel_running": bool(active),
            "public_url": str((active or {}).get("url") or ""),
            "tunnel_port": (active or {}).get("port"),
            "local_url": f"http://127.0.0.1:{port}",
            "passcode_enabled": bool(passcode),
            "passcode": passcode,
        }

    @app.post("/api/live-host/start")
    async def api_start_live_host(
        request: Request,
        response: Response,
        payload: dict[str, int] | None = Body(default=None),
    ) -> dict:
        port = int((payload or {}).get("port") or request.url.port or 8765)
        passcode = ensure_dashboard_passcode(resolved_env_path)
        _set_session_cookie(response, passcode, request)
        try:
            info = await asyncio.to_thread(
                start_cloudflare_tunnel,
                port,
                state_path=resolved_tunnel_state_path,
                log_path=resolved_tunnel_log_path,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {
            "cloudflared_installed": True,
            "tunnel_running": True,
            "public_url": info["url"],
            "tunnel_port": info["port"],
            "local_url": f"http://127.0.0.1:{port}",
            "passcode_enabled": True,
            "passcode": passcode,
        }

    @app.post("/api/live-host/stop")
    def api_stop_live_host(request: Request) -> dict:
        stop_cloudflare_tunnel(resolved_tunnel_state_path)
        passcode = _current_passcode()
        port = request.url.port or 8765
        return {
            "cloudflared_installed": bool(find_cloudflared_executable()),
            "tunnel_running": False,
            "public_url": "",
            "tunnel_port": None,
            "local_url": f"http://127.0.0.1:{port}",
            "passcode_enabled": bool(passcode),
            "passcode": passcode,
        }

    @app.post("/api/live-host/rotate-passcode")
    def api_rotate_passcode(request: Request, response: Response) -> dict:
        new_code = generate_passcode()
        save_dashboard_passcode(new_code, resolved_env_path)
        _set_session_cookie(response, new_code, request)
        return {"passcode_enabled": True, "passcode": new_code}

    def _resolve_request(
        req: FillRequest | None,
    ) -> tuple[AppConfig, list[PersonProfile], str, BrowserMode, WindowLayout, WorkflowMode, bool, bool]:
        cfg = config_store.load()
        request = req or FillRequest()

        date_format = request.date_format or cfg.date_format
        custom_date = request.custom_date if request.custom_date is not None else cfg.custom_date
        browser_mode = request.browser_mode or cfg.browser_mode
        layout = request.layout or cfg.layout
        workflow_mode = request.workflow_mode or cfg.workflow_mode

        date_value = resolve_date_value(date_format, custom_date)

        if request.profile_ids:
            selected_set = set(request.profile_ids)
            profiles = [p for p in cfg.profiles if p.id in selected_set]
        else:
            profiles = [p for p in cfg.profiles if p.enabled]

        require_approval = bool(request.require_email_approval or cfg.email_approval_mode)
        return (
            cfg,
            profiles,
            date_value,
            browser_mode,
            layout,
            workflow_mode,
            request.send_notifications,
            require_approval,
        )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/config")
    def get_config() -> dict:
        cfg = config_store.load()
        return {
            "config": cfg.model_dump(),
            "today_preview": resolve_date_value(cfg.date_format, cfg.custom_date),
        }

    @app.put("/api/config")
    def update_config(payload: AppConfig) -> dict:
        saved = config_store.save(payload)
        return {
            "config": saved.model_dump(),
            "today_preview": resolve_date_value(saved.date_format, saved.custom_date),
        }

    @app.post("/api/config/reset")
    def reset_config() -> dict:
        saved = config_store.reset()
        return {
            "config": saved.model_dump(),
            "today_preview": resolve_date_value(saved.date_format, saved.custom_date),
        }

    @app.get("/api/status", response_model=ChromeStatusResponse)
    def chrome_status() -> ChromeStatusResponse:
        cfg = config_store.load()
        return get_chrome_status(cfg.chrome_path)

    @app.get("/api/schedule", response_model=WindowsScheduleStatus)
    def get_schedule() -> WindowsScheduleStatus:
        cfg = config_store.load()
        return get_windows_schedule_status(fallback_time=cfg.notifications.schedule_time)

    @app.post("/api/schedule", response_model=WindowsScheduleStatus)
    def install_schedule(payload: dict[str, str] | None = None) -> WindowsScheduleStatus:
        cfg = config_store.load()
        raw_time = ((payload or {}).get("schedule_time") or cfg.notifications.schedule_time).strip()
        try:
            hhmm = normalize_schedule_time(raw_time)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        cfg.notifications.schedule_time = hhmm
        config_store.save(cfg)
        return install_windows_schedule(time_hhmm=hhmm)

    @app.delete("/api/schedule", response_model=WindowsScheduleStatus)
    def delete_schedule() -> WindowsScheduleStatus:
        return remove_windows_schedule()

    @app.get("/api/notifications")
    def get_notifications() -> dict:
        cfg = config_store.load()
        sender, app_password, _ = load_smtp_credentials(cfg.notifications.sender_email)
        return {
            "enabled": cfg.notifications.enabled,
            "sender_email": sender,
            "password_configured": bool(app_password),
            "recipients": cfg.notifications.recipients,
            "mobile_numbers": cfg.notifications.mobile_numbers,
            "schedule_time": cfg.notifications.schedule_time,
        }

    @app.put("/api/notifications")
    def update_notifications(payload: NotificationCredentialsPayload) -> dict:
        cfg = config_store.load()
        cfg.notifications.enabled = payload.enabled
        cfg.notifications.sender_email = payload.sender_email.strip()
        if payload.recipients:
            cfg.notifications.recipients = [r.strip() for r in payload.recipients if r.strip()]
        if payload.mobile_numbers:
            cfg.notifications.mobile_numbers = [m.strip() for m in payload.mobile_numbers if m.strip()]
        cfg.notifications.schedule_time = normalize_schedule_time(payload.schedule_time)
        saved = config_store.save(cfg)

        save_smtp_credentials(
            sender_email=saved.notifications.sender_email,
            app_password=payload.app_password,
            recipients=saved.notifications.recipients,
        )
        sender, app_password, _ = load_smtp_credentials(saved.notifications.sender_email)
        return {
            "enabled": saved.notifications.enabled,
            "sender_email": sender,
            "password_configured": bool(app_password),
            "recipients": saved.notifications.recipients,
            "mobile_numbers": saved.notifications.mobile_numbers,
            "schedule_time": saved.notifications.schedule_time,
        }

    @app.post("/api/notifications/test", response_model=NotificationResult)
    def test_notifications() -> NotificationResult:
        cfg = config_store.load()
        date_value = resolve_date_value(cfg.date_format, cfg.custom_date)
        profiles = [p for p in cfg.profiles if p.enabled] or cfg.profiles
        return send_gmail_notification(cfg, profiles, date_value, stage="test")

    @app.post("/api/fill", response_model=RunResponse)
    async def trigger_fill(req: FillRequest | None = None) -> RunResponse:
        cfg, profiles, date_value, browser_mode, layout, workflow_mode, _, _ = _resolve_request(req)
        return await runner(cfg, profiles, date_value, browser_mode, layout, workflow_mode)

    @app.post("/api/run/start", response_model=RunStateSnapshot)
    async def start_guided_run(http_request: Request, req: FillRequest | None = None) -> RunStateSnapshot:
        (
            cfg,
            profiles,
            date_value,
            browser_mode,
            layout,
            workflow_mode,
            send_notes,
            require_approval,
        ) = _resolve_request(req)

        if workflow_mode == "sequential":
            sent_stages: set[str] = set()
            base_url = resolve_public_base_url(
                str(http_request.base_url).rstrip("/"),
                local_port=http_request.url.port,
                env_path=resolved_env_path,
                state_path=resolved_tunnel_state_path,
                forwarded_proto=http_request.headers.get("x-forwarded-proto", ""),
                forwarded_host=http_request.headers.get("x-forwarded-host", ""),
            )

            def _on_state(snap: RunStateSnapshot) -> None:
                should_email = send_notes or require_approval
                if not should_email:
                    return
                if (
                    snap.state == "waiting_for_email_approval"
                    and "approval_request" not in sent_stages
                ):
                    sent_stages.add("approval_request")
                    threading.Thread(
                        target=send_gmail_notification,
                        kwargs={
                            "config": cfg,
                            "profiles": profiles,
                            "date_value": date_value,
                            "stage": "approval_request",
                            "approval_url": snap.approval_url,
                        },
                        daemon=True,
                    ).start()
                elif (
                    snap.state == "waiting_for_submit"
                    and snap.active_index == 0
                    and "ready" not in sent_stages
                ):
                    sent_stages.add("ready")
                    threading.Thread(
                        target=send_gmail_notification,
                        args=(cfg, profiles, date_value, "ready"),
                        daemon=True,
                    ).start()
                elif snap.state == "completed" and "submitted" not in sent_stages:
                    sent_stages.add("submitted")
                    threading.Thread(
                        target=send_gmail_notification,
                        args=(cfg, profiles, date_value, "submitted"),
                        daemon=True,
                    ).start()

            return await manager.start_sequential(
                cfg,
                profiles,
                date_value,
                browser_mode,
                layout,
                on_state_change=_on_state,
                require_email_approval=require_approval,
                base_url=base_url,
            )

        await manager.cancel()
        res = await runner(cfg, profiles, date_value, browser_mode, layout, workflow_mode)
        needs_login = any(r.status == "needs_login" for r in res.results)
        return RunStateSnapshot(
            run_id=uuid.uuid4().hex[:10],
            state="needs_login" if needs_login else ("completed" if res.ok else "error"),
            active_index=max(0, len(res.results) - 1),
            total_profiles=len(profiles),
            mode_used=res.mode_used,
            layout_used=res.layout_used,
            workflow_used=workflow_mode,
            date_used=res.date_used,
            summary=res.summary,
            results=res.results,
        )

    @app.get("/api/run", response_model=RunStateSnapshot)
    def get_run_status() -> RunStateSnapshot:
        return manager.get_snapshot()

    @app.post("/api/run/next", response_model=RunStateSnapshot)
    async def advance_run_next() -> RunStateSnapshot:
        return await manager.advance_next()

    @app.post("/api/run/approve", response_model=RunStateSnapshot)
    async def approve_run_submit(
        token: str = "",
        payload: dict[str, str] | None = Body(default=None),
    ) -> RunStateSnapshot:
        provided = (token or (payload or {}).get("token") or "").strip()
        try:
            return await manager.approve_with_token(provided)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/approve", response_class=HTMLResponse)
    def approve_landing_page(token: str = "") -> HTMLResponse:
        safe_token_js = json.dumps(token.strip())
        html_page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Approve &amp; Submit Attendance</title>
  <style>
    body {{ font-family: "Segoe UI", Arial, sans-serif; background: #f5f7f4; color: #14221e; margin: 0; padding: 36px 20px; }}
    .box {{ max-width: 560px; margin: 0 auto; background: #fff; border: 1px solid #d6dfd9; border-radius: 10px; padding: 24px; }}
    h1 {{ margin: 0 0 8px; font-size: 1.35rem; }}
    .status {{ margin: 14px 0; padding: 12px 14px; border-radius: 8px; background: #e3f3ed; color: #094a39; font-weight: 600; }}
    .err {{ background: #fee4e2; color: #b42318; }}
    ul {{ margin: 12px 0 0; padding-left: 20px; color: #53645e; }}
    a {{ color: #0f6e56; font-weight: 600; }}
  </style>
</head>
<body>
  <div class="box">
    <h1>Submitting Internship Attendance</h1>
    <div id="status" class="status">Confirming approval token and submitting queued attendance forms...</div>
    <ul id="list"></ul>
    <p style="margin-top:18px;"><a href="/">Open Attendance Dashboard</a></p>
  </div>
  <script>
    (async function () {{
      const token = {safe_token_js};
      const statusEl = document.getElementById("status");
      const listEl = document.getElementById("list");
      function renderSnap(snap) {{
        statusEl.textContent = snap.summary || snap.state;
        statusEl.className = snap.state === "error" ? "status err" : "status";
        listEl.innerHTML = (snap.results || []).map(r =>
          "<li><strong>" + r.person_name + "</strong> (" + r.register_number + "): " + r.status + " — " + r.message + "</li>"
        ).join("");
      }}
      try {{
        const res = await fetch("/api/run/approve", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ token }})
        }});
        const data = await res.json();
        if (!res.ok) {{
          statusEl.textContent = data.detail || "Approval rejected.";
          statusEl.className = "status err";
          return;
        }}
        renderSnap(data);
        const timer = setInterval(async () => {{
          const poll = await fetch("/api/run?token=" + encodeURIComponent(token));
          const snap = await poll.json();
          renderSnap(snap);
          if (!["starting", "submitting", "advancing", "waiting_for_email_approval"].includes(snap.state)) {{
            clearInterval(timer);
          }}
        }}, 600);
      }} catch (err) {{
        statusEl.textContent = "Failed: " + (err.message || err);
        statusEl.className = "status err";
      }}
    }})();
  </script>
</body>
</html>"""
        return HTMLResponse(content=html_page)

    @app.post("/api/run/cancel", response_model=RunStateSnapshot)
    async def cancel_run() -> RunStateSnapshot:
        return await manager.cancel()

    @app.post("/api/open-photo-folder")
    def open_photo_folder(payload: dict[str, str] | None = None) -> dict[str, str]:
        cfg = config_store.load()
        raw_path = ((payload or {}).get("path") or cfg.photo_folder or "").strip()
        if not raw_path:
            raise HTTPException(status_code=400, detail="No Geo Tag Photo folder path configured.")
        folder = Path(raw_path).expanduser()
        if not folder.is_dir():
            raise HTTPException(status_code=404, detail=f"Folder not found: {folder}")

        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(folder)])
        return {"opened": str(folder)}

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.get("/")
        def serve_index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
