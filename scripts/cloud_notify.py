"""Cloud runner for GitHub Actions daily 10:30 AM IST attendance Gmail notifications."""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config_store import ConfigStore
from app.models import format_schedule_time_12h, resolve_date_value
from app.notifier import send_gmail_notification


def main() -> int:
    cfg = ConfigStore().load()
    tz_name = os.environ.get("TZ_NAME") or cfg.notifications.timezone or "Asia/Kolkata"
    today_ist = datetime.now(ZoneInfo(tz_name)).date()
    date_value = resolve_date_value(cfg.date_format, cfg.custom_date, today=today_ist)

    profiles = [p for p in cfg.profiles if p.enabled]
    if not profiles:
        print("No enabled intern profiles in data/config.json; skipping alert.")
        return 0

    sched_label = format_schedule_time_12h(cfg.notifications.schedule_time)
    order_hint = " -> ".join(p.name for p in profiles)
    result = send_gmail_notification(
        config=cfg,
        profiles=profiles,
        date_value=date_value,
        stage="cloud_reminder",
        extra_note=(
            f"Sent by GitHub Actions daily {sched_label} IST schedule. "
            f"Open each link one-by-one in order ({order_hint}) so Google Forms never asks to update progress."
        ),
    )
    print(result.message)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
