"""Команды бота через Dispatcher.feed_update с фейковой сессией Telegram (без сети)."""
import asyncio
import datetime as dt

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import Chat, Message, Update, User

from bot import TelegramNotifier, build_router
from tests.test_cycle import make

OWNER = 111


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, SendMessage):
            self.sent.append((method.chat_id, method.text))
            return Message(message_id=len(self.sent), date=dt.datetime.now(), chat=Chat(id=method.chat_id, type="private"),
                           text=method.text)
        if isinstance(method, DeleteMessage):
            return True
        return True

    async def stream_content(self, *a, **kw):  # pragma: no cover
        yield b""

    async def close(self):
        pass


def upd(text, chat_id=OWNER, n=[0]):
    n[0] += 1
    return Update(update_id=n[0], message=Message(
        message_id=n[0], date=dt.datetime.now(), chat=Chat(id=chat_id, type="private"),
        from_user=User(id=chat_id, is_bot=False, first_name="I"), text=text,
        entities=[{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]))


def test_commands(tmp_path):
    async def scenario():
        fake, mon, _ = make(tmp_path)
        session = FakeSession()
        bot = Bot("123:ABC", session=session, default=DefaultBotProperties(parse_mode="HTML"))
        mon.n = TelegramNotifier(bot, OWNER)
        dp = Dispatcher(monitor=mon)
        dp.include_router(build_router(OWNER))

        async def say(text, chat=OWNER):
            session.sent.clear()
            await dp.feed_update(bot, upd(text, chat))
            return "\n".join(t for _, t in session.sent)

        assert await say("/status", chat=999) == ""          # чужой чат — тишина
        assert "Проверяю" in await say("/check")
        out = await say("/status")
        assert "Курсов: 1" in out and "Интервал: 10 мин" in out
        assert "Assignment 3" in await say("/deadlines")
        assert "Текущие оценки" in await say("/grades")
        assert "выключены" in await say("/mute csci")
        assert mon.st.muted() == {1: "CSCI 341 — Database Systems"}
        assert "включены" in await say("/unmute 1")
        assert "Минимум 5" in await say("/interval 2")
        assert "15 мин" in await say("/interval 15")
        assert mon.interval_min == 15
        assert "Использование" in await say("/token bad!")
        out = await say("/token " + "t" * 32)
        assert "Токен принят" in out
        await mon.c.close()

    asyncio.run(scenario())
