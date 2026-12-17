"""Windows Task Scheduler management for daily local attendance runs."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from app.config_store import BASE_DIR
from app.models import WindowsScheduleStatus, normalize_schedule_time


DEFAULT_TASK_NAME = "InternshipAttendanceDaily"
LEGACY_TASK_NAMES = ("InternshipAttendanceDaily1030AM",)
SCHEDULED_LAUNCHER_PATH = BASE_DIR / "run_daily_schedule.bat"
LEGACY_LAUNCHER_PATH = BASE_DIR / "run_daily_1030am.bat"


def write_scheduled_launcher_script(
    launcher_path: Path | None = None,
    python_exe: str | None = None,
) -> Path:
    """Create/update the batch wrapper invoked by Windows Task Scheduler."""
    target = launcher_path or SCHEDULED_LAUNCHER_PATH
    py = python_exe or sys.executable
    log_path = BASE_DIR / "data" / "scheduler.log"
    content = (
        "@echo off\n"
        f'cd /d "{BASE_DIR}"\n'
        'if not exist "data" mkdir "data"\n'
        f'echo [%date% %time%] Starting scheduled attendance run... >> "{log_path}"\n'
        f'"{py}" "{BASE_DIR / "cli.py"}" --email-approval >> "{log_path}" 2>&1\n'
    )
    target.write_text(content, encoding="utf-8")
    return target


def _parse_schtasks_list(output: str) -> dict[str, str]:
    """Parse key-value output from `schtasks /Query /FO LIST /V`."""
    parsed: dict[str, str] = {}
    for line in (output or "").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        parsed[key.strip().lower()] = value.strip()
    return parsed


def _delete_task_quiet(task_name: str) -> None:
    subprocess.run(
        ["schtasks.exe", "/Delete", "/TN", task_name, "/F"],
        capture_output=True,
        text=True,
        check=False,
    )


def get_windows_schedule_status(
    task_name: str = DEFAULT_TASK_NAME,
    fallback_time: str = "11:00",
) -> WindowsScheduleStatus:
    """Inspect whether the daily Windows Task Scheduler job is installed."""
    if os.name != "nt":
        return WindowsScheduleStatus(
            supported=False,
            task_name=task_name,
            installed=False,
            schedule_time=fallback_time,
            message="Windows Task Scheduler is only available on Windows hosts.",
        )

    proc = subprocess.run(
        ["schtasks.exe", "/Query", "/TN", task_name, "/FO", "LIST", "/V"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return WindowsScheduleStatus(
            supported=True,
            task_name=task_name,
            installed=False,
            schedule_time=fallback_time,
            message="Daily Windows schedule is not enabled yet.",
        )

    info = _parse_schtasks_list(proc.stdout)
    start_time_raw = info.get("start time", "")
    extracted_time = fallback_time
    m = re.search(r"(\d{1,2}:\d{2})", start_time_raw)
    if m:
        extracted_time = m.group(1).zfill(5)

    return WindowsScheduleStatus(
        supported=True,
        task_name=task_name,
        installed=True,
        schedule_time=extracted_time,
        next_run_time=info.get("next run time", ""),
        status_text=info.get("status", "Ready"),
        command=info.get("task to run", ""),
        message=f"Daily Windows schedule is active at {extracted_time}.",
    )


def install_windows_schedule(
    time_hhmm: str = "11:00",
    task_name: str = DEFAULT_TASK_NAME,
) -> WindowsScheduleStatus:
    """Create or update the daily Windows Task Scheduler task for the current user."""
    normalized = normalize_schedule_time(time_hhmm)
    if os.name != "nt":
        return WindowsScheduleStatus(
            supported=False,
            task_name=task_name,
            installed=False,
            schedule_time=normalized,
            message="Windows Task Scheduler is only available on Windows hosts.",
        )

    for legacy in LEGACY_TASK_NAMES:
        if legacy != task_name:
            _delete_task_quiet(legacy)
    if LEGACY_LAUNCHER_PATH.is_file():
        try:
            LEGACY_LAUNCHER_PATH.unlink()
        except OSError:
            pass

    launcher = write_scheduled_launcher_script()
    ps_script = (
        f'$action = New-ScheduledTaskAction -Execute "{launcher}" -WorkingDirectory "{BASE_DIR}"; '
        f'$trigger = New-ScheduledTaskTrigger -Daily -At "{normalized}"; '
        "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable; "
        f'Register-ScheduledTask -TaskName "{task_name}" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null'
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps_script],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        cmd = [
            "schtasks.exe",
            "/Create",
            "/TN",
            task_name,
            "/TR",
            f'"{launcher}"',
            "/SC",
            "DAILY",
            "/ST",
            normalized,
            "/F",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "Unknown scheduler error").strip()
            return WindowsScheduleStatus(
                supported=True,
                task_name=task_name,
                installed=False,
                schedule_time=normalized,
                message=f"Failed to register Windows schedule: {err}",
            )

    return get_windows_schedule_status(task_name=task_name, fallback_time=normalized)


def remove_windows_schedule(task_name: str = DEFAULT_TASK_NAME) -> WindowsScheduleStatus:
    """Delete the daily Windows Task Scheduler task if present."""
    if os.name != "nt":
        return WindowsScheduleStatus(
            supported=False,
            task_name=task_name,
            installed=False,
            schedule_time="11:00",
            message="Windows Task Scheduler is only available on Windows hosts.",
        )

    for legacy in LEGACY_TASK_NAMES:
        if legacy != task_name:
            _delete_task_quiet(legacy)

    proc = subprocess.run(
        ["schtasks.exe", "/Delete", "/TN", task_name, "/F"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        return WindowsScheduleStatus(
            supported=True,
            task_name=task_name,
            installed=False,
            schedule_time="11:00",
            message=f"Schedule removed or not present. {err}".strip(),
        )

    return WindowsScheduleStatus(
        supported=True,
        task_name=task_name,
        installed=False,
        schedule_time="11:00",
        message="Daily Windows schedule disabled.",
    )
