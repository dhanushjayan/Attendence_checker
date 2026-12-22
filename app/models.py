"""Pydantic models, Google Form prefill URLs, and formatting utilities."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal
from urllib.parse import urlencode

from pydantic import BaseModel, Field, field_validator


DateFormatMode = Literal["DD/MM/YYYY", "YYYY-MM-DD", "DD-MM-YYYY", "custom", "blank"]
BrowserMode = Literal["auto", "running", "dedicated"]
WindowLayout = Literal["side_by_side", "tabs"]
WorkflowMode = Literal["sequential", "simultaneous_profiles", "simultaneous_shared"]


class PersonProfile(BaseModel):
    """Attendance details for a single intern."""

    id: str = Field(..., min_length=1)
    enabled: bool = True
    register_number: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    company_name: str = Field(..., min_length=1)
    reporting_time: str = Field(default="8:00 AM", min_length=1)
    designation: str = Field(..., min_length=1)
    supervisor_name: str = Field(..., min_length=1)
    supervisor_contact: str = Field(..., min_length=1)
    photo_folder: str = ""

    @field_validator("reporting_time")
    @classmethod
    def validate_reporting_time(cls, value: str) -> str:
        """Ensure reporting_time can be parsed cleanly into 12-hour components."""
        parse_reporting_time(value)
        return value.strip()


class NotificationSettings(BaseModel):
    """Non-secret notification and schedule preferences (safe to commit to GitHub)."""

    enabled: bool = True
    sender_email: str = "hemanath.r65@gmail.com"
    recipients: list[str] = Field(
        default_factory=lambda: [
            "252410024.sclas@saveetha.com",
            "252410002.sclas@saveetha.com",
            "252410007.sclas@saveetha.com",
            "hemanath.r65@gmail.com",
        ]
    )
    mobile_numbers: list[str] = Field(default_factory=lambda: ["7603934793", "7200702655", "7708433177"])
    schedule_time: str = "11:00"
    timezone: str = "Asia/Kolkata"

    @field_validator("schedule_time")
    @classmethod
    def validate_schedule_time(cls, value: str) -> str:
        """Ensure 24-hour HH:MM format for Windows Task Scheduler."""
        return normalize_schedule_time(value)


class AppConfig(BaseModel):
    """Persistent application configuration."""

    form_url: str
    form_title: str = "Internship Attendance BCA 'A' Section Batch 2024-2027"
    date_format: DateFormatMode = "DD/MM/YYYY"
    custom_date: str = ""
    browser_mode: BrowserMode = "auto"
    layout: WindowLayout = "side_by_side"
    workflow_mode: WorkflowMode = "sequential"
    chrome_path: str = ""
    photo_folder: str = ""
    email_approval_mode: bool = False
    auto_submit: Literal[False] = False
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    profiles: list[PersonProfile] = Field(default_factory=list)


class FillRequest(BaseModel):
    """Parameters for a single attendance fill run."""

    date_format: DateFormatMode | None = None
    custom_date: str | None = None
    browser_mode: BrowserMode | None = None
    layout: WindowLayout | None = None
    workflow_mode: WorkflowMode | None = None
    profile_ids: list[str] | None = None
    send_notifications: bool = False
    require_email_approval: bool = False


class FieldVerification(BaseModel):
    """Readback verification state for a single Google Form question."""

    field_key: str
    label: str
    expected: str
    actual: str
    ok: bool


class FormFillResult(BaseModel):
    """Execution outcome for one opened Google Form tab/window."""

    profile_id: str
    person_name: str
    register_number: str
    status: Literal["pending", "filled", "submitted", "needs_login", "error"]
    message: str
    page_url: str = ""
    draft_warning_seen: bool = False
    submitted: bool = False
    fields: list[FieldVerification] = Field(default_factory=list)


class ChromeStatusResponse(BaseModel):
    """Status of available Chrome automation targets."""

    chrome_executable: str | None
    running_chrome_cdp_ready: bool
    running_chrome_endpoint: str | None = None
    dedicated_profile_dir: str
    dedicated_chrome_cdp_ready: bool
    dedicated_chrome_signed_in_hint: bool


class RunResponse(BaseModel):
    """Overall result of opening and filling attendance forms."""

    ok: bool
    mode_used: str
    layout_used: WindowLayout
    workflow_used: WorkflowMode = "sequential"
    date_used: str
    summary: str
    results: list[FormFillResult] = Field(default_factory=list)


class RunStateSnapshot(BaseModel):
    """Live status snapshot for background sequential or simultaneous runs."""

    run_id: str = ""
    state: Literal[
        "idle",
        "starting",
        "waiting_for_submit",
        "waiting_for_email_approval",
        "submitting",
        "advancing",
        "needs_login",
        "completed",
        "cancelled",
        "error",
    ] = "idle"
    active_index: int = -1
    total_profiles: int = 0
    mode_used: str = ""
    layout_used: WindowLayout = "side_by_side"
    workflow_used: WorkflowMode = "sequential"
    date_used: str = ""
    approval_url: str = ""
    summary: str = ""
    results: list[FormFillResult] = Field(default_factory=list)


class NotificationResult(BaseModel):
    """Outcome of sending a Gmail notification."""

    ok: bool
    method: str
    recipients: list[str] = Field(default_factory=list)
    message: str


class NotificationCredentialsPayload(BaseModel):
    """Payload for updating local .env Gmail SMTP settings."""

    sender_email: str
    app_password: str = ""
    recipients: list[str] = Field(default_factory=list)
    mobile_numbers: list[str] = Field(default_factory=list)
    enabled: bool = True
    schedule_time: str = "11:00"


class WindowsScheduleStatus(BaseModel):
    """Status of the local Windows Task Scheduler 10:30 AM daily task."""

    supported: bool
    task_name: str
    installed: bool
    schedule_time: str
    next_run_time: str = ""
    status_text: str = ""
    command: str = ""
    message: str = ""


_TIME_PATTERN = re.compile(
    r"^\s*(\d{1,2})\s*(?::\s*(\d{1,2}))?\s*([ap]\.?m\.?)?\s*$",
    re.IGNORECASE,
)

_HHMM_24_PATTERN = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def normalize_schedule_time(raw: str) -> str:
    """Validate and normalize 24-hour HH:MM schedule strings (e.g. '11:00')."""
    match = _HHMM_24_PATTERN.match(raw or "")
    if not match:
        raise ValueError(f"Schedule time must be 24-hour HH:MM (e.g. '11:00'): {raw!r}")
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Schedule time out of range: {raw!r}")
    return f"{hour:02d}:{minute:02d}"


def format_schedule_time_12h(hhmm: str) -> str:
    """Format 24-hour HH:MM (e.g. '11:00', '14:30') into '11:00 AM' / '2:30 PM'."""
    normalized = normalize_schedule_time(hhmm)
    hour_s, min_s = normalized.split(":")
    hour = int(hour_s)
    period = "AM" if hour < 12 else "PM"
    hour12 = 12 if hour % 12 == 0 else hour % 12
    return f"{hour12}:{min_s} {period}"


def parse_reporting_time(raw: str) -> tuple[str, str, Literal["AM", "PM"]]:
    """Parse flexible time strings (e.g. '8:00 am', '14:30') into (hour_2d, min_2d, period).

    Google Forms Time widgets with `isDuration=false` expect 12-hour `1..12` hour,
    `00..59` minute, and `AM` or `PM`.
    """
    match = _TIME_PATTERN.match(raw or "")
    if not match:
        raise ValueError(f"Invalid reporting time format: {raw!r}. Expected e.g. '8:00 AM'.")

    hour = int(match.group(1))
    minute = int(match.group(2) or "0")
    period_raw = (match.group(3) or "").replace(".", "").upper()

    if not 0 <= minute <= 59:
        raise ValueError(f"Minute out of range (0-59) in {raw!r}.")

    if period_raw in ("AM", "PM"):
        if not 1 <= hour <= 12:
            raise ValueError(f"12-hour clock hour must be 1-12 when {period_raw} is specified: {raw!r}.")
        period: Literal["AM", "PM"] = period_raw  # type: ignore[assignment]
    else:
        if not 0 <= hour <= 23:
            raise ValueError(f"Hour out of range (0-23) in {raw!r}.")
        if hour == 0:
            hour = 12
            period = "AM"
        elif hour < 12:
            period = "AM"
        elif hour == 12:
            period = "PM"
        else:
            hour -= 12
            period = "PM"

    return f"{hour:02d}", f"{minute:02d}", period


def to_24h_time(raw: str) -> str:
    """Convert flexible reporting_time (e.g. '8:00 AM') into 24h 'HH:MM' for prefill URLs."""
    h12, m2d, period = parse_reporting_time(raw)
    hour = int(h12)
    if period == "AM":
        hour24 = 0 if hour == 12 else hour
    else:
        hour24 = 12 if hour == 12 else hour + 12
    return f"{hour24:02d}:{m2d}"


def build_prefilled_form_url(form_url: str, profile: PersonProfile, date_value: str) -> str:
    """Build a Google Forms prefilled link (`?usp=pp_url&entry.*`) for mobile or backup use."""
    base = form_url.split("?")[0]
    params: list[tuple[str, str]] = [
        ("usp", "pp_url"),
        ("entry.1229001317", profile.register_number.strip()),
        ("entry.1750006130", profile.name.strip()),
        ("entry.1658021481", date_value.strip()),
        ("entry.906814969", profile.company_name.strip()),
        ("entry.453167029", to_24h_time(profile.reporting_time)),
        ("entry.1218878544", profile.designation.strip()),
        ("entry.528179338", profile.supervisor_name.strip()),
        ("entry.1388574936", profile.supervisor_contact.strip()),
    ]
    return f"{base}?{urlencode(params)}"


def resolve_date_value(
    mode: DateFormatMode,
    custom_date: str = "",
    today: date | None = None,
) -> str:
    """Resolve the Date string to fill based on selected mode and local date."""
    current = today or datetime.now().date()
    if mode == "blank":
        return ""
    if mode == "custom":
        return custom_date.strip()
    if mode == "DD/MM/YYYY":
        return current.strftime("%d/%m/%Y")
    if mode == "YYYY-MM-DD":
        return current.strftime("%Y-%m-%d")
    if mode == "DD-MM-YYYY":
        return current.strftime("%d-%m-%Y")
    raise ValueError(f"Unsupported date format mode: {mode!r}")
