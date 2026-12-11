"""Точка входа: запускает Telegram-бота и планировщик проверок Moodle."""
from __future__ import annotations

import asyncio
import logging
import sys
from logging.handlers import RotatingFileHandler

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from bot import COMMANDS, TelegramNotifier, build_router
from config import Settings
from moodle_client import MoodleClient
from monitor import Monitor
from storage import Storage

log = logging.getLogger("moodle_bot")


class RedactSecrets(logging.Filter):
    """Вырезает токены из любых логов — на случай, если они попадут в текст исключения."""

    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self.secrets = [s for s in secrets if s and len(s) >= 8]

    def add(self, secret: str) -> None:
        if secret and len(secret) >= 8 and secret not in self.secrets:
            self.secrets.append(secret)

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.secrets:
            return True
        msg = record.getMessage()
        redacted = msg
        for s in self.secrets:
            redacted = redacted.replace(s, "***")
        if redacted != msg:
            record.msg, record.args = redacted, None
        return True


def setup_logging(settings: Settings, redact: RedactSecrets) -> None:
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    file_h = RotatingFileHandler(settings.log_dir / "bot.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    console_h = logging.StreamHandler(sys.stdout)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (file_h, console_h):
        h.setFormatter(fmt)
        h.addFilter(redact)
        root.addHandler(h)
    # httpx/aiogram на DEBUG могут печатать URL с токеном бота — держим их выше
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("aiogram").setLevel(logging.INFO)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def amain() -> int:
    settings = Settings()
    problems = settings.validate()
    if problems:
        print("Ошибка конфигурации:\n  " + "\n  ".join(problems) + "\nСм. .env.example", file=sys.stderr)
        return 2

    redact = RedactSecrets([settings.moodle_token, settings.telegram_bot_token])
    setup_logging(settings, redact)

    storage = Storage(settings.db_path)
    client = MoodleClient(
        settings.moodle_url, settings.moodle_token,
        concurrency=settings.concurrency, timeout=settings.request_timeout,
    )
    bot = Bot(
        settings.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True),
    )
    notifier = TelegramNotifier(bot, settings.telegram_chat_id)
    monitor = Monitor(settings, storage, client, notifier)
    client.token = monitor.resolve_token()
    redact.add(client.token)

    # чтобы токен, присланный через /token, тоже вырезался из логов
    original_set_token = monitor.set_token

    def set_token_and_redact(token: str) -> None:
        redact.add(token)
        original_set_token(token)

    monitor.set_token = set_token_and_redact  # type: ignore[method-assign]

    dp = Dispatcher(monitor=monitor)
    dp.include_router(build_router(settings.telegram_chat_id))

    try:
        await bot.set_my_commands(COMMANDS)
    except Exception:  # noqa: BLE001
        log.warning("Не удалось установить список команд")

    log.info("Старт: Moodle %s, интервал %d мин, chat_id настроен", settings.moodle_url, monitor.interval_min)
    sched = asyncio.create_task(monitor.scheduler(), name="scheduler")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        sched.cancel()
        await asyncio.gather(sched, return_exceptions=True)
        await client.close()
        await bot.session.close()
        storage.close()
    return 0


def main() -> None:
    try:
        sys.exit(asyncio.run(amain()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
