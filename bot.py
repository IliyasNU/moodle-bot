"""Telegram-часть: команды и отправка уведомлений (aiogram 3)."""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from datetime import datetime

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import BotCommand, Message

from formatter import esc, format_deadlines, format_grades
from monitor import Monitor

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="status", description="Последняя проверка, курсы, ошибки"),
    BotCommand(command="check", description="Проверить прямо сейчас"),
    BotCommand(command="grades", description="Текущие оценки"),
    BotCommand(command="deadlines", description="Дедлайны на 7 дней"),
    BotCommand(command="mute", description="Выключить уведомления по курсу"),
    BotCommand(command="unmute", description="Включить уведомления по курсу"),
    BotCommand(command="interval", description="Интервал проверки, мин"),
    BotCommand(command="token", description="Обновить токен Moodle"),
]

_TAG_RE = re.compile(r"<[^>]+>")


class TelegramNotifier:
    """Отправка в единственный разрешённый чат с ретраями и защитой от flood-limit."""

    def __init__(self, bot: Bot, chat_id: int) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def send(self, text: str) -> None:
        async with self._lock:
            for attempt in range(5):
                gap = 0.5 - (time.monotonic() - self._last)
                if gap > 0:
                    await asyncio.sleep(gap)
                try:
                    await self.bot.send_message(self.chat_id, text[:4096])
                    self._last = time.monotonic()
                    return
                except TelegramRetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
                except TelegramBadRequest as e:
                    # кривой HTML — шлём как обычный текст, чтобы не потерять уведомление
                    log.warning("BadRequest при отправке (%s), отправляю без разметки", e.message[:100])
                    plain = html.unescape(_TAG_RE.sub("", text))[:4096]
                    try:
                        await self.bot.send_message(self.chat_id, plain, parse_mode=None)
                    except TelegramBadRequest:
                        log.exception("Не удалось отправить сообщение")
                    self._last = time.monotonic()
                    return
                except TelegramNetworkError:
                    await asyncio.sleep(2 ** attempt)
            log.error("Сообщение не отправлено после ретраев")


def _fmt_dt(ts, monitor: Monitor) -> str:
    if not ts:
        return "ещё не было"
    return datetime.fromtimestamp(int(ts), monitor.s.tz).strftime("%d.%m.%Y %H:%M:%S")


def build_router(chat_id: int) -> Router:
    router = Router(name="owner")
    # бот отвечает только владельцу; всё остальное молча игнорируется
    router.message.filter(F.chat.id == chat_id)

    async def reply(message: Message, texts: list[str] | str) -> None:
        for t in [texts] if isinstance(texts, str) else texts:
            await message.answer(t)

    @router.message(CommandStart())
    @router.message(Command("status"))
    async def cmd_status(message: Message, monitor: Monitor) -> None:
        st = monitor.st
        entities = st.load_entities()
        courses = monitor.course_names(entities)
        muted = st.muted()
        errors = st.get("last_errors", []) or []
        skipped = st.get("last_skipped", []) or []
        lines = [
            "🤖 <b>Moodle-бот</b>",
            f"Moodle: {esc(monitor.c.base_url)}",
            f"Последняя проверка: {_fmt_dt(st.get('last_check'), monitor)} "
            f"({'✅' if st.get('last_ok') else '❌'}, {st.get('last_duration', '—')} с)",
            f"Последняя успешная: {_fmt_dt(st.get('last_success'), monitor)}",
            f"Следующая: {_fmt_dt(monitor.next_run, monitor) if monitor.next_run else '—'}",
            f"Интервал: {monitor.interval_min} мин",
            f"Курсов: {len(courses)}, элементов: {len(entities)}",
        ]
        if monitor.c.site_info:
            lines.append(f"Moodle {esc(monitor.c.site_info.get('release', ''))}, функций API: {len(monitor.c.functions)}")
        if st.get("token_alert"):
            lines.append("🔑 Токен недействителен — пришли новый: /token …")
        if muted:
            lines.append("🔇 Заглушены: " + ", ".join(esc(n) for n in muted.values()))
        missing = monitor.missing_features()
        if missing:
            lines.append("⚠️ Не отслеживается (API закрыт): " + ", ".join(missing))
        if errors:
            lines.append(f"\n❗ Ошибки последней проверки ({len(errors)}):")
            lines += [f"• {esc(e)}" for e in errors[:15]]
        if skipped:
            lines.append(f"⏭ Пропущено областей (пустой ответ): {len(skipped)}")
        if message.text and message.text.startswith("/start"):
            lines.append("\nКоманды: /status /check /grades /deadlines /mute /unmute /interval /token")
        await reply(message, "\n".join(lines))

    @router.message(Command("check"))
    async def cmd_check(message: Message, monitor: Monitor) -> None:
        if monitor.lock.locked():
            await message.answer("⏳ Проверка уже идёт, дождись её окончания.")
            return
        await message.answer("🔄 Проверяю…")
        s = await monitor.run_cycle()
        if s.ok:
            txt = "✅ Готово. " + ("Базовый снимок сохранён." if s.baseline else f"Изменений: {s.events}.")
            if s.errors:
                txt += f" Ошибок при сборе: {len(s.errors)} (/status)."
        else:
            txt = f"❌ Проверка не удалась: {esc(s.message or '; '.join(s.errors)[:300])}"
        await message.answer(txt)

    @router.message(Command("grades"))
    async def cmd_grades(message: Message, monitor: Monitor) -> None:
        entities = monitor.st.load_entities()
        await reply(message, format_grades(entities.values(), monitor.course_names(entities), set(monitor.st.muted())))

    @router.message(Command("deadlines"))
    async def cmd_deadlines(message: Message, monitor: Monitor) -> None:
        days = 7
        entities = monitor.st.load_entities()
        cal = await monitor.live_calendar(days)
        items = monitor.deadline_items(entities, cal, days * 86400)
        await reply(message, format_deadlines(items, monitor.s.tz, days))

    def _find_courses(monitor: Monitor, query: str) -> list[tuple[int, str]]:
        entities = monitor.st.load_entities()
        courses = [(e.course_id, e.title, (e.data.get("shortname") or "")) for e in entities.values() if e.kind == "course"]
        q = query.strip().lower()
        if q.isdigit():
            exact = [(cid, n) for cid, n, _ in courses if cid == int(q)]
            if exact:
                return exact
        exact = [(cid, n) for cid, n, sn in courses if sn.lower() == q or n.lower() == q]
        if exact:
            return exact
        return [(cid, n) for cid, n, sn in courses if q in n.lower() or q in sn.lower()]

    @router.message(Command("mute"))
    async def cmd_mute(message: Message, command: CommandObject, monitor: Monitor) -> None:
        if not command.args:
            names = monitor.course_names()
            await message.answer(
                "Использование: <code>/mute &lt;id, код или часть названия&gt;</code>\n\n"
                + "\n".join(f"<code>{cid}</code> — {esc(n)}" for cid, n in sorted(names.items(), key=lambda x: x[1]))
            )
            return
        found = _find_courses(monitor, command.args)
        if not found:
            await message.answer("Курс не найден. /mute без аргументов покажет список.")
        elif len(found) > 1:
            await message.answer("Подходит несколько курсов, уточни (можно по id):\n"
                                 + "\n".join(f"<code>{cid}</code> — {esc(n)}" for cid, n in found))
        else:
            cid, name = found[0]
            monitor.st.mute(cid, name)
            await message.answer(f"🔇 Уведомления по курсу «{esc(name)}» выключены. /unmute {cid} — вернуть.")

    @router.message(Command("unmute"))
    async def cmd_unmute(message: Message, command: CommandObject, monitor: Monitor) -> None:
        muted = monitor.st.muted()
        if not command.args:
            if not muted:
                await message.answer("Заглушённых курсов нет.")
            else:
                await message.answer(
                    "🔇 Заглушены:\n" + "\n".join(f"<code>{cid}</code> — {esc(n)}" for cid, n in muted.items())
                    + "\n\n<code>/unmute &lt;курс&gt;</code> или <code>/unmute all</code>"
                )
            return
        if command.args.strip().lower() == "all":
            monitor.st.unmute()
            await message.answer("🔔 Уведомления включены для всех курсов.")
            return
        found = [(cid, n) for cid, n in _find_courses(monitor, command.args) if cid in muted]
        if not found:
            q = command.args.strip().lower()
            found = [(cid, n) for cid, n in muted.items() if q == str(cid) or q in n.lower()]
        if len(found) != 1:
            await message.answer("Не понял, какой курс. /unmute без аргументов покажет список.")
            return
        monitor.st.unmute(found[0][0])
        await message.answer(f"🔔 Уведомления по курсу «{esc(found[0][1])}» включены.")

    @router.message(Command("interval"))
    async def cmd_interval(message: Message, command: CommandObject, monitor: Monitor) -> None:
        arg = (command.args or "").strip()
        if not arg.isdigit():
            await message.answer(f"Сейчас: {monitor.interval_min} мин. Использование: <code>/interval 15</code> (минимум 5)")
            return
        minutes = int(arg)
        if minutes < 5:
            await message.answer("Минимум 5 минут, чтобы не долбить Moodle.")
            return
        monitor.set_interval(minutes)
        await message.answer(f"⏱ Интервал: {monitor.interval_min} мин.")

    @router.message(Command("token"))
    async def cmd_token(message: Message, command: CommandObject, monitor: Monitor) -> None:
        token = (command.args or "").strip()
        try:
            await message.delete()   # не оставляем токен в истории чата
        except TelegramBadRequest:
            pass
        if not re.fullmatch(r"[A-Za-z0-9]{16,64}", token):
            await message.answer("Использование: <code>/token НОВЫЙ_ТОКЕН</code> (32 символа из get_token.py)")
            return
        old = monitor.c.token
        monitor.c.token = token
        try:
            await monitor.c.load_site_info()
        except Exception as e:  # noqa: BLE001
            monitor.c.token = old
            await message.answer(f"❌ Токен не подошёл: {esc(type(e).__name__)} {esc(str(e)[:200])}")
            return
        monitor.set_token(token)
        await message.answer("✅ Токен принят и сохранён. Запускаю проверку…")
        if not monitor.lock.locked():
            s = await monitor.run_cycle()
            await message.answer("Готово." if s.ok else f"Проверка не удалась: {esc(s.message)}")

    return router
