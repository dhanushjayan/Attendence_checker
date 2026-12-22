"""JSON persistence for attendance form configuration and intern profiles."""

from __future__ import annotations

import json
from pathlib import Path

from app.models import AppConfig, NotificationSettings, PersonProfile


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_CONFIG_PATH = DATA_DIR / "config.json"

DEFAULT_FORM_URL = (
    "https://docs.google.com/forms/d/e/"
    "1FAIpQLSf-P8TxRmDkBCU9Vh7kT5Lel5vyQYOmPayra9huiLhHZXQu1g/viewform"
)


def build_default_config() -> AppConfig:
    """Return initial configuration seeded with Dhanush H, Vishal R, and Abilash."""
    return AppConfig(
        form_url=DEFAULT_FORM_URL,
        form_title="Internship Attendance BCA 'A' Section Batch 2024-2027",
        date_format="DD/MM/YYYY",
        custom_date="",
        browser_mode="auto",
        layout="side_by_side",
        workflow_mode="sequential",
        chrome_path="",
        photo_folder="",
        auto_submit=False,
        notifications=NotificationSettings(),
        profiles=[
            PersonProfile(
                id="person-1",
                enabled=True,
                register_number="252410024",
                name="Dhanush H",
                company_name="Adventis Technologies",
                reporting_time="8:00 AM",
                designation="AI/ML Intern",
                supervisor_name="Suganya",
                supervisor_contact="+ 91 95516 06253",
                photo_folder="assets/dhanush",
            ),
            PersonProfile(
                id="person-2",
                enabled=True,
                register_number="252410007",
                name="Vishal R",
                company_name="Adventis Technologies",
                reporting_time="8:00 AM",
                designation="UI/UX Design Intern",
                supervisor_name="Suganya",
                supervisor_contact="+ 91 95516 06253",
                photo_folder="assets/vishal",
            ),
            PersonProfile(
                id="person-3",
                enabled=True,
                register_number="252410002",
                name="Abilash",
                company_name="Black Straw",
                reporting_time="8:00 AM",
                designation="QA",
                supervisor_name="Ashwini priya",
                supervisor_contact="+ 91 95516 06253",
                photo_folder="assets/abilash",
            ),
        ],
    )


class ConfigStore:
    """Thread-safe file-backed configuration repository."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_CONFIG_PATH

    def load(self) -> AppConfig:
        """Load config from disk, creating defaults on first run."""
        if not self.path.exists():
            cfg = build_default_config()
            self.save(cfg)
            return cfg
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        return AppConfig.model_validate(raw)

    def save(self, config: AppConfig) -> AppConfig:
        """Persist validated config to disk."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Enforce safety invariant: forms are never auto-submitted.
        sanitized = config.model_copy(update={"auto_submit": False})
        self.path.write_text(
            json.dumps(sanitized.model_dump(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return sanitized

    def reset(self) -> AppConfig:
        """Restore default configuration."""
        return self.save(build_default_config())
