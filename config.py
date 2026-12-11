"""Конфигурация: .env + списки шумных полей."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

MIN_INTERVAL_MIN = 5

# --------------------------------------------------------------------------- шум
# Поля, изменение которых НЕ считается изменением (для всех типов сущностей).
GLOBAL_IGNORED_FIELDS: set[str] = {
    "lastaccess",
    "timeaccessed",
    "completed",
    "completion",
    "completionstate",
    "completiondata",
    "completionexpected",
    "progress",
    "isfavourite",
    "hidden",          # у курса это «скрыть с дашборда» — пользовательская настройка
    "fileurl",         # содержит токен
    "token",
    "lastmodified",
    "timeviewed",
}

# Поля, игнорируемые только для конкретного типа сущности.
KIND_IGNORED_FIELDS: dict[str, set[str]] = {
    "course": {"startdate"},
    "grade": {
        "gradedategraded",
        "gradedatesubmitted",
        "weightformatted",
        "contributiontocoursetotal",
        "percentageformatted",
        "rangeformatted",
    },
    "coursegrade": {"weightformatted", "contributiontocoursetotal", "rangeformatted"},
    # номер секции сдвигается у всех секций ниже, когда добавляют новую — шум
    "section": {"number"},
    # переименование секции не должно давать событие по каждому модулю внутри неё
    "module": {"section_name"},
    "assign": {"timemodified"},
    "submission": {"submitted_at", "gradeddate"},
    # timemodified/numreplies обсуждения используются только чтобы решить,
    # перезапрашивать ли посты; сами новые посты приходят отдельными событиями
    "discussion": {"timemodified", "numreplies"},
    "notification": {"read", "timeread"},
}

# Типы, которые API отдаёт «окном» (последние N). Их исчезновение — не удаление.
STICKY_KINDS: set[str] = {"discussion", "notification", "calendar"}


def _extra_ignored_from_env() -> None:
    """IGNORE_FIELDS=field1,kind.field2 — дополнительные шумные поля из .env."""
    raw = os.getenv("IGNORE_FIELDS", "")
    for item in filter(None, (x.strip() for x in raw.split(","))):
        if "." in item:
            kind, fld = item.split(".", 1)
            KIND_IGNORED_FIELDS.setdefault(kind, set()).add(fld)
        else:
            GLOBAL_IGNORED_FIELDS.add(item)


_extra_ignored_from_env()


def ignored_fields(kind: str) -> set[str]:
    return GLOBAL_IGNORED_FIELDS | KIND_IGNORED_FIELDS.get(kind, set())


# ---------------------------------------------------------------------- settings

def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


@dataclass
class Settings:
    moodle_url: str = field(default_factory=lambda: os.getenv("MOODLE_URL", "https://moodle.nu.edu.kz").rstrip("/"))
    moodle_token: str = field(default_factory=lambda: os.getenv("MOODLE_TOKEN", ""))
    telegram_bot_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: int = field(default_factory=lambda: _int("TELEGRAM_CHAT_ID", 0))
    poll_interval_min: int = field(default_factory=lambda: max(MIN_INTERVAL_MIN, _int("POLL_INTERVAL_MIN", 10)))
    tz_name: str = field(default_factory=lambda: os.getenv("TZ", "Asia/Almaty"))
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", BASE_DIR / "data")))
    log_dir: Path = field(default_factory=lambda: Path(os.getenv("LOG_DIR", BASE_DIR / "logs")))
    concurrency: int = field(default_factory=lambda: min(5, max(1, _int("MOODLE_CONCURRENCY", 4))))
    request_timeout: float = field(default_factory=lambda: float(_int("MOODLE_TIMEOUT_SEC", 40)))
    group_threshold: int = field(default_factory=lambda: max(2, _int("GROUP_THRESHOLD", 3)))
    reminders: bool = field(default_factory=lambda: os.getenv("DEADLINE_REMINDERS", "1") not in ("0", "false", "no"))
    reminder_hours: tuple[int, ...] = field(
        default_factory=lambda: tuple(
            sorted({int(x) for x in os.getenv("REMINDER_HOURS", "24,3").split(",") if x.strip().isdigit()}, reverse=True)
        )
    )
    discussions_per_forum: int = field(default_factory=lambda: _int("DISCUSSIONS_PER_FORUM", 10))
    notifications_limit: int = field(default_factory=lambda: _int("NOTIFICATIONS_LIMIT", 30))
    # сколько подряд упавших циклов (сеть/5xx) до алерта «Moodle недоступен»
    outage_alert_after: int = field(default_factory=lambda: _int("OUTAGE_ALERT_AFTER", 3))

    @property
    def tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.tz_name)
        except Exception:  # noqa: BLE001
            return ZoneInfo("Asia/Almaty")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "moodle_bot.sqlite3"

    def validate(self) -> list[str]:
        problems = []
        if not self.moodle_url:
            problems.append("MOODLE_URL не задан")
        if not self.telegram_bot_token:
            problems.append("TELEGRAM_BOT_TOKEN не задан")
        if not self.telegram_chat_id:
            problems.append("TELEGRAM_CHAT_ID не задан")
        return problems
