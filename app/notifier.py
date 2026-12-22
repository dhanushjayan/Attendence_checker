"""Gmail notification builder, .env secret manager, and SMTP sender."""

from __future__ import annotations

import html
import imaplib
import os
import smtplib
from email import message_from_bytes
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import quote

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

NotificationStage = Literal["ready", "approval_request", "submitted", "cloud_reminder", "test"]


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
    approval_url: str = "",
    sender_email: str = "",
) -> tuple[str, str, str]:
    """Return (subject, plain_body, html_body) for an attendance email notification."""
    date_label = date_value.strip() or "Today"
    count_label = "both" if len(profiles) == 2 else f"all {len(profiles)}"
    names_list = ", ".join(p.name for p in profiles) or "interns"

    if stage == "approval_request":
        subject = f"[Action Required] Click Submit to Record Attendance ({date_label})"
        lead = (
            f"Attendance details and Geo Tag Photos for {date_label} are filled and verified. "
            f"Review the summary below and click the Submit button in this email to automatically submit {count_label} forms."
        )
    elif stage == "ready":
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
    if approval_url.strip():
        plain_lines.extend(
            [
                f"SUBMIT {count_label.upper()} FORMS AUTOMATICALLY: {approval_url.strip()}",
                "",
            ]
        )
    if extra_note.strip():
        plain_lines.extend([extra_note.strip(), ""])

    html_rows: list[str] = []
    for idx, profile in enumerate(profiles, start=1):
        prefill = build_prefilled_form_url(form_url, profile, date_value)
        photo_note = profile.photo_folder.strip() or "(manual upload)"
        plain_lines.extend(
            [
                f"{idx}. {profile.name} ({profile.register_number}) — {profile.designation}",
                f"   Date: {date_label} | Time: {profile.reporting_time} | Company: {profile.company_name} | Photo: {photo_note}",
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
                Time: <code>{html.escape(profile.reporting_time)}</code><br/>
                Photo: <code>{html.escape(photo_note)}</code>
              </td>
              <td style="padding:10px 12px;border-bottom:1px solid #d6dfd9;">
                <a href="{html.escape(prefill)}" style="display:inline-block;padding:8px 14px;background:#edf1ed;color:#14221e;text-decoration:none;border-radius:6px;font-weight:600;font-size:13px;border:1px solid #d6dfd9;">
                  View / Manual Form
                </a>
              </td>
            </tr>
            """
        )

    plain_lines.append("Note: Always verify Reporting Time and Geo Tag Photo details before approving submission.")
    plain_body = "\n".join(plain_lines)

    approval_block = ""
    if approval_url.strip():
        mailto_btn = ""
        if "token=" in approval_url and sender_email.strip():
            token_val = approval_url.split("token=", 1)[1].split("&", 1)[0]
            mailto_href = (
                f"mailto:{quote(sender_email.strip())}"
                f"?subject={quote(f'APPROVE ATTENDANCE {token_val}')}"
                f"&body={quote(f'APPROVE {token_val}')}"
            )
            mailto_btn = (
                f'<a href="{html.escape(mailto_href)}" style="display:inline-block;margin:0 10px 8px 0;padding:12px 20px;background:#0f6e56;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:700;font-size:15px;">'
                "Approve &amp; Submit (Tap Send from Phone)"
                "</a>"
            )
        laptop_btn = (
            f'<a href="{html.escape(approval_url.strip())}" style="display:inline-block;margin:0 0 8px 0;padding:12px 18px;background:#ffffff;color:#0f6e56;text-decoration:none;border-radius:8px;font-weight:700;font-size:14px;border:1px solid #0f6e56;">'
            "Submit from Laptop Browser"
            "</a>"
        )
        approval_block = (
            '<div style="margin:0 0 18px;padding:16px;background:#e3f3ed;border:1px solid #a9d9c8;border-radius:8px;">'
            f'<p style="margin:0 0 10px;color:#094a39;font-size:14px;font-weight:600;">Ready to submit {html.escape(names_list)}:</p>'
            f"{mailto_btn}{laptop_btn}"
            '<p style="margin:8px 0 0;color:#094a39;font-size:12px;">'
            "On mobile phone: tap <strong>Approve &amp; Submit (Tap Send from Phone)</strong> and press Send in Gmail (or just reply <strong>APPROVE</strong>). "
            "On your laptop itself, you can click <strong>Submit from Laptop Browser</strong> directly."
            "</p>"
            "</div>"
        )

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
    {approval_block}
    {extra_html}
    <table style="width:100%;border-collapse:collapse;border:1px solid #d6dfd9;border-radius:8px;">
      <thead>
        <tr style="background:#edf1ed;text-align:left;font-size:12px;color:#53645e;">
          <th style="padding:8px 12px;">Intern</th>
          <th style="padding:8px 12px;">Details</th>
          <th style="padding:8px 12px;">Backup Link</th>
        </tr>
      </thead>
      <tbody>
        {''.join(html_rows)}
      </tbody>
    </table>
    <p style="margin:14px 0 0;color:#53645e;font-size:12px;">
      Clicking Approve &amp; Submit triggers your local attendance dashboard on this PC and submits all {len(profiles)} enabled forms one-by-one automatically.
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
    approval_url: str = "",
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
        approval_url=approval_url,
        sender_email=sender,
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


def _decode_mime_header(raw_val: str) -> str:
    """Decode RFC 2047 email header strings cleanly."""
    parts = decode_header(raw_val or "")
    out: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(chunk)
    return "".join(out)


def _extract_plain_text(msg) -> str:
    """Extract plain text content from an email.message.Message."""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/plain" and "attachment" not in disp.lower():
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    return payload.decode(charset, errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    return str(msg.get_payload() or "")


def poll_imap_for_approval(
    config: AppConfig,
    token: str,
    env_path: Path | None = None,
    imap_factory: Callable[..., imaplib.IMAP4_SSL] | None = None,
) -> str | None:
    """Check Gmail INBOX via IMAP for a mobile approval reply matching `token`.

    Returns the verified sender email address if approved, otherwise None.
    """
    if not (token or "").strip():
        return None
    sender, app_password, env_recipients = load_smtp_credentials(
        default_sender=config.notifications.sender_email,
        env_path=env_path,
    )
    if not sender or not app_password:
        return None

    allowed_senders = {
        addr.strip().lower()
        for addr in [sender, *(config.notifications.recipients or env_recipients)]
        if addr.strip()
    }
    factory = imap_factory or (lambda: imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=15))

    try:
        with factory() as imap:
            imap.login(sender, app_password)
            imap.select("INBOX", readonly=True)
            typ, data = imap.search(None, "TEXT", f'"{token}"')
            if typ != "OK" or not data or not data[0]:
                return None

            msg_ids = data[0].split()[-15:]
            for msg_id in reversed(msg_ids):
                f_typ, f_data = imap.fetch(msg_id, "(RFC822)")
                if f_typ != "OK" or not f_data:
                    continue
                raw_bytes = None
                for item in f_data:
                    if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                        raw_bytes = bytes(item[1])
                        break
                if raw_bytes is None:
                    continue

                parsed = message_from_bytes(raw_bytes)
                from_addr = parseaddr(parsed.get("From", ""))[1].strip().lower()
                if from_addr not in allowed_senders:
                    continue

                subject = _decode_mime_header(parsed.get("Subject", ""))
                subj_lower = subject.lower()
                # Ignore our own outgoing request email.
                if "[action required]" in subj_lower and not subj_lower.startswith("re:"):
                    continue

                body = _extract_plain_text(parsed)
                if f"approve attendance {token}".lower() in subj_lower or f"approve {token}".lower() in body.lower():
                    return from_addr

                if subj_lower.startswith("re:") and token in body:
                    top_lines = []
                    for line in body.splitlines():
                        stripped = line.strip()
                        if stripped.startswith(">") or stripped.lower().startswith("on ") and stripped.lower().endswith("wrote:"):
                            break
                        top_lines.append(stripped.lower())
                    top_text = " ".join(top_lines)
                    if any(word in top_text for word in ("approve", "submit", "confirm", "ok", "yes")):
                        return from_addr
    except Exception:
        return None

    return None
