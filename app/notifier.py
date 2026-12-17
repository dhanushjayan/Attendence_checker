"""Gmail notification builder, .env secret manager, and SMTP sender."""

from __future__ import annotations

import html
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Literal

from dotenv import dotenv_values

from app.config_store import BASE_DIR
from app.models import (
    AppConfig,
    NotificationResult,
    PersonProfile,
    build_prefilled_form_url,
    format_schedule_time_12h,
)


DEFAULT_ENV_PATH = BASE_DIR / ".env"

NotificationStage = Literal["ready", "submitted", "cloud_reminder", "test"]


def load_smtp_credentials(
    default_sender: str = "hemanath.r65@gmail.com",
    env_path: Path | None = None,
) -> tuple[str, str, list[str]]:
    """Read SMTP_EMAIL, SMTP_APP_PASSWORD, and optional NOTIFY_EMAILS from env or .env."""
    target = env_path or DEFAULT_ENV_PATH
    file_vals = dotenv_values(target) if target.is_file() else {}

    sender = (
        os.environ.get("SMTP_EMAIL")
        or str(file_vals.get("SMTP_EMAIL") or "")
        or default_sender
    ).strip()

    password_raw = (
        os.environ.get("SMTP_APP_PASSWORD")
        or str(file_vals.get("SMTP_APP_PASSWORD") or "")
    )
    app_password = password_raw.replace(" ", "").strip()

    env_recipients_raw = (
        os.environ.get("NOTIFY_EMAILS")
        or str(file_vals.get("NOTIFY_EMAILS") or "")
    ).strip()
    env_recipients = [r.strip() for r in env_recipients_raw.split(",") if r.strip()]

    return sender, app_password, env_recipients


def save_smtp_credentials(
    sender_email: str,
    app_password: str,
    recipients: list[str] | None = None,
    env_path: Path | None = None,
) -> None:
    """Persist Gmail SMTP credentials in local .env (kept out of git)."""
    target = env_path or DEFAULT_ENV_PATH
    existing = dict(dotenv_values(target)) if target.is_file() else {}

    existing["SMTP_EMAIL"] = sender_email.strip()
    if app_password.strip():
        existing["SMTP_APP_PASSWORD"] = app_password.replace(" ", "").strip()
    if recipients is not None:
        cleaned = [r.strip() for r in recipients if r.strip()]
        existing["NOTIFY_EMAILS"] = ",".join(cleaned)

    lines = [
        "# Local Gmail SMTP credentials (ignored by git)",
        *(f"{k}={v}" for k, v in existing.items() if v is not None),
    ]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_notification_email(
    profiles: list[PersonProfile],
    date_value: str,
    form_url: str,
    stage: NotificationStage,
    extra_note: str = "",
    schedule_label: str = "11:00 AM",
) -> tuple[str, str, str]:
    """Return (subject, plain_body, html_body) for an attendance email notification."""
    date_label = date_value.strip() or "Today"

    if stage == "ready":
        subject = f"[{schedule_label}] Attendance Ready ({date_label}) — Attach Geo Tag Photo & Submit"
        lead = (
            f"Form 1 for {date_label} is pre-filled and waiting on your PC. "
            "Attach each Geo Tag Photo and click Submit (Person 2 opens automatically right after Person 1)."
        )
    elif stage == "submitted":
        subject = f"[Submitted] Internship Attendance Complete ({date_label})"
        lead = f"All enabled internship attendance forms for {date_label} were submitted."
    elif stage == "cloud_reminder":
        subject = f"[{schedule_label} Reminder] Internship Attendance ({date_label}) — Pre-filled Links"
        lead = (
            f"Daily {schedule_label} attendance reminder for {date_label}. "
            "Use the 1-tap pre-filled links below on your phone or laptop, attach today's Geo Tag Photo, and submit."
        )
    else:
        subject = f"[Test] Internship Attendance Alerts Connected ({date_label})"
        lead = (
            "Your Gmail notification setup is working! Daily alerts and pre-filled mobile links "
            "will be sent to these recipients."
        )

    plain_lines = [lead, ""]
    if extra_note.strip():
        plain_lines.extend([extra_note.strip(), ""])

    html_rows: list[str] = []
    for idx, profile in enumerate(profiles, start=1):
        prefill = build_prefilled_form_url(form_url, profile, date_value)
        plain_lines.extend(
            [
                f"{idx}. {profile.name} ({profile.register_number}) — {profile.designation}",
                f"   Date: {date_label} | Time: {profile.reporting_time} | Company: {profile.company_name}",
                f"   Open pre-filled form: {prefill}",
                "",
            ]
        )
        html_rows.append(
            f"""
            <tr>
              <td style="padding:10px 12px;border-bottom:1px solid #d6dfd9;">
                <strong>{html.escape(profile.name)}</strong><br/>
                <span style="color:#53645e;font-size:13px;">{html.escape(profile.register_number)} · {html.escape(profile.designation)}</span>
              </td>
              <td style="padding:10px 12px;border-bottom:1px solid #d6dfd9;font-size:13px;">
                Date: <code>{html.escape(date_label)}</code><br/>
                Time: <code>{html.escape(profile.reporting_time)}</code>
              </td>
              <td style="padding:10px 12px;border-bottom:1px solid #d6dfd9;">
                <a href="{html.escape(prefill)}" style="display:inline-block;padding:8px 14px;background:#0f6e56;color:#ffffff;text-decoration:none;border-radius:6px;font-weight:600;font-size:13px;">
                  Open Pre-filled Form
                </a>
              </td>
            </tr>
            """
        )

    plain_lines.append("Note: Always verify Reporting Time and attach your Geo Tag Photo before clicking Submit.")
    plain_body = "\n".join(plain_lines)

    extra_html = (
        f'<p style="margin:0 0 14px;padding:10px 12px;background:#fef3c7;border-radius:6px;color:#9a4a06;font-size:13px;">{html.escape(extra_note.strip())}</p>'
        if extra_note.strip()
        else ""
    )

    html_body = f"""<!doctype html>
<html>
<body style="font-family:Segoe UI,Arial,sans-serif;background:#f5f7f4;color:#14221e;padding:20px;">
  <div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #d6dfd9;border-radius:10px;padding:22px;">
    <h2 style="margin:0 0 8px;color:#14221e;font-size:18px;">Internship Attendance ({html.escape(date_label)})</h2>
    <p style="margin:0 0 16px;color:#53645e;font-size:14px;line-height:1.5;">{html.escape(lead)}</p>
    {extra_html}
    <table style="width:100%;border-collapse:collapse;border:1px solid #d6dfd9;border-radius:8px;">
      <thead>
        <tr style="background:#edf1ed;text-align:left;font-size:12px;color:#53645e;">
          <th style="padding:8px 12px;">Intern</th>
          <th style="padding:8px 12px;">Details</th>
          <th style="padding:8px 12px;">Mobile / Quick Link</th>
        </tr>
      </thead>
      <tbody>
        {''.join(html_rows)}
      </tbody>
    </table>
    <p style="margin:14px 0 0;color:#53645e;font-size:12px;">
      Always verify Reporting Time and attach today's Geo Tag Photo before clicking Submit.
    </p>
  </div>
</body>
</html>"""

    return subject, plain_body, html_body


def send_gmail_notification(
    config: AppConfig,
    profiles: list[PersonProfile],
    date_value: str,
    stage: NotificationStage,
    extra_note: str = "",
    env_path: Path | None = None,
    smtp_factory: Callable[..., smtplib.SMTP_SSL] | None = None,
) -> NotificationResult:
    """Send a Gmail notification via SMTP SSL using local .env or environment secrets."""
    sender, app_password, env_recipients = load_smtp_credentials(
        default_sender=config.notifications.sender_email,
        env_path=env_path,
    )
    recipients = config.notifications.recipients or env_recipients
    recipients = [r.strip() for r in recipients if r.strip()]

    if not config.notifications.enabled and stage != "test":
        return NotificationResult(
            ok=False,
            method="gmail_smtp",
            recipients=recipients,
            message="Email notifications are disabled in settings.",
        )

    if not recipients:
        return NotificationResult(
            ok=False,
            method="gmail_smtp",
            recipients=[],
            message="No recipient email addresses configured.",
        )

    if not sender or not app_password:
        return NotificationResult(
            ok=False,
            method="gmail_smtp",
            recipients=recipients,
            message=(
                "Gmail App Password (SMTP_APP_PASSWORD) is not configured yet in .env. "
                "Create an App Password at https://myaccount.google.com/apppasswords and save it in Dashboard -> Notifications."
            ),
        )

    schedule_label = format_schedule_time_12h(config.notifications.schedule_time)
    subject, plain_body, html_body = build_notification_email(
        profiles=profiles,
        date_value=date_value,
        form_url=config.form_url,
        stage=stage,
        extra_note=extra_note,
        schedule_label=schedule_label,
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

    factory = smtp_factory or (lambda: smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20))
    try:
        with factory() as smtp:
            smtp.login(sender, app_password)
            smtp.send_message(msg)
        return NotificationResult(
            ok=True,
            method="gmail_smtp",
            recipients=recipients,
            message=f"Sent '{subject}' to {', '.join(recipients)}.",
        )
    except Exception as exc:
        return NotificationResult(
            ok=False,
            method="gmail_smtp",
            recipients=recipients,
            message=f"Gmail SMTP send failed: {exc}",
        )
