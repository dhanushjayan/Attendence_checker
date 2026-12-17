"""FastAPI application serving the Attendance Launcher dashboard and automation API."""

from __future__ import annotations

import os
import subprocess
import threading
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.chrome_manager import get_chrome_status
from app.config_store import BASE_DIR, ConfigStore
from app.form_filler import AttendanceRunManager, run_attendance_fill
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
) -> FastAPI:
    """Create and configure the FastAPI instance."""
    config_store = store or ConfigStore()
    runner = fill_runner or _default_fill_runner
    manager = run_manager or AttendanceRunManager()

    @asynccontextmanager
    async def _lifespan(_: FastAPI):
        try:
            yield
        finally:
            await manager.cancel()

    app = FastAPI(
        title="Internship Attendance Auto-Filler",
        description="Opens and fills daily Google Form attendance sheets without auto-submitting.",
        version="2.1.0",
        lifespan=_lifespan,
    )

    def _resolve_request(
        req: FillRequest | None,
    ) -> tuple[AppConfig, list[PersonProfile], str, BrowserMode, WindowLayout, WorkflowMode, bool]:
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

        return cfg, profiles, date_value, browser_mode, layout, workflow_mode, request.send_notifications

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
        cfg, profiles, date_value, browser_mode, layout, workflow_mode, _ = _resolve_request(req)
        return await runner(cfg, profiles, date_value, browser_mode, layout, workflow_mode)

    @app.post("/api/run/start", response_model=RunStateSnapshot)
    async def start_guided_run(req: FillRequest | None = None) -> RunStateSnapshot:
        cfg, profiles, date_value, browser_mode, layout, workflow_mode, send_notes = _resolve_request(req)

        if workflow_mode == "sequential":
            sent_stages: set[str] = set()

            def _on_state(snap: RunStateSnapshot) -> None:
                if not send_notes:
                    return
                if snap.state == "waiting_for_submit" and snap.active_index == 0 and "ready" not in sent_stages:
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
                cfg, profiles, date_value, browser_mode, layout, on_state_change=_on_state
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
