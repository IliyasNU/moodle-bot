"""Цикл проверки: сбор → diff → уведомления, плюс напоминания о дедлайнах и статус."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass, field
from typing import Protocol

from config import Settings
from differ import diff
from formatter import format_events, format_reminder
from models import Entity
from moodle_client import MoodleClient, MoodleError, MoodleUnavailableError, TokenInvalidError
from snapshot import Collector
from storage import Storage

log = logging.getLogger(__name__)

# функции, без которых соответствующий раздел не отслеживается
FEATURES: dict[str, list[str]] = {
    "Курсы (запись/отписка)": ["core_enrol_get_users_courses"],
    "Контент курса (секции, модули, файлы)": ["core_course_get_contents"],
    "Оценки и фидбэк": ["gradereport_user_get_grade_items"],
    "Задания": ["mod_assign_get_assignments"],
    "Статус сдачи и фидбэк по заданиям": ["mod_assign_get_submission_status"],
    "Квизы": ["mod_quiz_get_quizzes_by_courses"],
    "Попытки и оценки квизов": ["mod_quiz_get_user_attempts"],
    "Форумы": ["mod_forum_get_forums_by_courses"],
    "Обсуждения": ["mod_forum_get_forum_discussions", "mod_forum_get_forum_discussions_paginated"],
    "Новые посты": ["mod_forum_get_discussion_posts", "mod_forum_get_forum_discussion_posts"],
    "Уведомления (колокольчик)": ["message_popup_get_popup_notifications", "core_message_get_messages"],
    "Календарь / дедлайны": ["core_calendar_get_action_events_by_timesort"],
}


class Notifier(Protocol):
    async def send(self, text: str) -> None: ...


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:16]


@dataclass
class CycleSummary:
    ok: bool
    events: int = 0
    sent: int = 0
    errors: list[str] = field(default_factory=list)
    baseline: bool = False
    message: str = ""


class Monitor:
    def __init__(self, settings: Settings, storage: Storage, client: MoodleClient, notifier: Notifier) -> None:
        self.s = settings
        self.st = storage
        self.c = client
        self.n = notifier
        self.lock = asyncio.Lock()
        self.reschedule = asyncio.Event()
        self.next_run: float | None = None
        self.last_calendar_events: list[dict] = []
        self.calendar_ok = False
        self.consecutive_failures = 0

    # ----------------------------------------------------------- settings

    @property
    def interval_min(self) -> int:
        return max(5, int(self.st.get("interval_min", self.s.poll_interval_min)))

    def set_interval(self, minutes: int) -> None:
        self.st.set("interval_min", max(5, int(minutes)))
        self.reschedule.set()

    def resolve_token(self) -> str:
        """MOODLE_TOKEN из .env, если только после него не прислали новый через /token."""
        env_token = self.s.moodle_token
        override = self.st.get("token_override")
        if isinstance(override, dict) and override.get("env_hash") == _h(env_token) and override.get("token"):
            return override["token"]
        return env_token

    def set_token(self, token: str) -> None:
        self.st.set("token_override", {"token": token, "env_hash": _h(self.s.moodle_token)})
        self.c.token = token

    def missing_features(self) -> list[str]:
        if not self.c.functions:
            return []
        return [name for name, fns in FEATURES.items() if not any(self.c.has(f) for f in fns)]

    def course_names(self, entities: dict[str, Entity] | None = None) -> dict[int, str]:
        entities = entities if entities is not None else self.st.load_entities()
        return {e.course_id: e.title for e in entities.values() if e.kind == "course"}

    # -------------------------------------------------------------- цикл

    async def scheduler(self) -> None:
        while True:
            try:
                await self.run_cycle()
            except Exception:  # noqa: BLE001
                log.exception("Цикл упал")
            last_end = time.time()
            while True:
                self.next_run = last_end + self.interval_min * 60
                timeout = max(0.0, self.next_run - time.time())
                try:
                    await asyncio.wait_for(self.reschedule.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    break
                self.reschedule.clear()   # интервал поменяли — пересчитываем время следующего запуска

    async def run_cycle(self) -> CycleSummary:
        async with self.lock:
            return await self._run_cycle()

    async def _run_cycle(self) -> CycleSummary:
        t0 = time.time()
        if not self.c.token:
            await self._token_alert("MOODLE_TOKEN не задан")
            return CycleSummary(ok=False, message="нет токена")
        try:
            await self.c.load_site_info()
            old = self.st.load_entities()
            known = self.st.known_scopes()
            res = await Collector(
                self.c, old, known,
                discussions_per_forum=self.s.discussions_per_forum,
                notifications_limit=self.s.notifications_limit,
            ).collect()
        except TokenInvalidError as e:
            await self._token_alert(e.errorcode)
            self._record(t0, ok=False, errors=[f"токен: {e.errorcode}"])
            return CycleSummary(ok=False, message="токен недействителен")
        except (MoodleUnavailableError, MoodleError) as e:
            self.consecutive_failures += 1
            log.warning("Цикл не удался: %s", e)
            self._record(t0, ok=False, errors=[str(e)[:200]])
            if self.consecutive_failures == self.s.outage_alert_after:
                await self.n.send(
                    f"⚠️ Moodle не отвечает уже {self.consecutive_failures} проверок подряд. "
                    "Продолжаю пытаться; напишу, когда заработает."
                )
            return CycleSummary(ok=False, errors=[str(e)])

        if self.consecutive_failures >= self.s.outage_alert_after:
            await self.n.send("✅ Moodle снова отвечает.")
        self.consecutive_failures = 0
        if self.st.get("token_alert"):
            self.st.set("token_alert", False)
            await self.n.send("✅ Токен Moodle снова работает.")

        self.last_calendar_events = res.calendar_events
        self.calendar_ok = res.calendar_ok

        d = diff(old, res.entities, res.ok_scopes, known, res.baseline_cutoffs)
        self.st.save_snapshot(d.merged, d.new_scopes)

        summary = CycleSummary(ok=True, errors=res.errors)
        if not self.st.get("baseline_done"):
            self.st.set("baseline_done", True)
            summary.baseline = True
            n_courses = sum(1 for e in d.merged.values() if e.kind == "course")
            msg = (
                f"👀 Отслеживаю {n_courses} курсов, {len(d.merged)} элементов.\n"
                f"Проверка каждые {self.interval_min} мин. Это базовый снимок — уведомлений о нём не будет."
            )
            missing = self.missing_features()
            if missing:
                msg += "\n\n⚠️ Недоступно на этом Moodle (функции API закрыты):\n" + "\n".join(f"• {m}" for m in missing)
            if res.errors:
                msg += f"\n\nОшибок при сборе: {len(res.errors)} (см. /status)"
            await self.n.send(msg)
        else:
            names = self.course_names(old) | self.course_names(d.merged)
            muted = set(self.st.muted())
            events = [ev for ev in d.events if ev.course_id not in muted or ev.kind == "course"]
            summary.events = len(events)
            for text in format_events(events, names, self.s.tz, self.s.group_threshold):
                await self.n.send(text)
                summary.sent += 1
            if d.events:
                log.info("Событий: %d (отправлено сообщений: %d, muted: %d)",
                         len(d.events), summary.sent, len(d.events) - len(events))

        if self.s.reminders:
            try:
                await self.send_reminders(d.merged)
            except Exception:  # noqa: BLE001
                log.exception("Ошибка напоминаний")

        self._record(t0, ok=True, errors=res.errors, events=summary.events, skipped=sorted(d.skipped_scopes))
        log.info("Цикл за %.1fs: событий %d, ошибок %d, вызовов API %d",
                 time.time() - t0, summary.events, len(res.errors), self.c.calls)
        return summary

    def _record(self, t0: float, ok: bool, errors: list[str], events: int = 0, skipped: list[str] | None = None) -> None:
        now = int(time.time())
        self.st.set("last_check", now)
        self.st.set("last_duration", round(time.time() - t0, 1))
        self.st.set("last_ok", ok)
        self.st.set("last_errors", errors[:30])
        self.st.set("last_skipped", (skipped or [])[:30])
        if ok:
            self.st.set("last_success", now)
            self.st.set("last_events", events)

    async def _token_alert(self, reason: str) -> None:
        if self.st.get("token_alert"):
            return
        self.st.set("token_alert", True)
        await self.n.send(
            "🔑 <b>Токен Moodle недействителен</b> (" + reason + ").\n"
            "Проверки остановлены, пока не будет нового токена.\n\n"
            "1) На компьютере: <code>python get_token.py</code> (способ 2, SSO)\n"
            "2) Пришли сюда: <code>/token НОВЫЙ_ТОКЕН</code> (сообщение сразу удалю)\n"
            "   или пропиши MOODLE_TOKEN в .env и перезапусти бота."
        )

    # -------------------------------------------------------- дедлайны

    def deadline_items(
        self, entities: dict[str, Entity], calendar_events: list[dict], horizon_sec: int, now: int | None = None
    ) -> list[dict]:
        now = now or int(time.time())
        until = now + horizon_sec
        names = self.course_names(entities)
        subs = {e.key.split(":", 1)[1]: e for e in entities.values() if e.kind == "submission"}
        qgrades = {e.key.split(":", 1)[1]: e for e in entities.values() if e.kind == "quizgrade"}
        items: dict[str, dict] = {}
        for e in entities.values():
            if e.kind == "assign":
                aid = e.key.split(":", 1)[1]
                sub = subs.get(aid)
                due = (sub.data.get("extensionduedate") if sub else 0) or e.data.get("duedate") or 0
                if now < due <= until:
                    done = sub is not None and sub.data.get("status") == "submitted"
                    items[f"cm:{e.data.get('cmid')}"] = {
                        "key": e.key, "name": e.title, "course": names.get(e.course_id), "course_id": e.course_id,
                        "ts": due, "url": e.url, "done": done if sub else None,
                    }
            elif e.kind == "quiz":
                close = e.data.get("timeclose") or 0
                if now < close <= until:
                    qg = qgrades.get(e.key.split(":", 1)[1])
                    done = bool(qg and any(a.get("state") == "finished" for a in qg.data.get("attempts", [])))
                    items[f"cm:{e.data.get('cmid')}"] = {
                        "key": e.key, "name": e.title, "course": names.get(e.course_id), "course_id": e.course_id,
                        "ts": close, "url": e.url, "done": done if qg else None,
                    }
        for ev in calendar_events:
            ts = int(ev.get("timesort") or 0)
            if not (now < ts <= until):
                continue
            cmid = None
            url = ev.get("url") or ""
            if "id=" in url:
                cmid = url.split("id=")[-1].split("&")[0]
            k = f"cm:{cmid}" if cmid else f"cal:{ev.get('id')}"
            if k in items:
                continue
            course = ev.get("course") or {}
            cid = int(course.get("id") or ev.get("courseid") or 0)
            items[k] = {
                "key": f"calendar:{ev.get('id')}", "name": ev.get("name") or "Событие",
                "course": course.get("fullname") or names.get(cid), "course_id": cid,
                "ts": ts, "url": url, "done": False,  # action events приходят только для несделанного
            }
        return list(items.values())

    async def live_calendar(self, days: int) -> list[dict]:
        if not self.c.has("core_calendar_get_action_events_by_timesort"):
            return []
        now = int(time.time())
        try:
            r = await self.c.call(
                "core_calendar_get_action_events_by_timesort",
                timesortfrom=now, timesortto=now + days * 86400, limitnum=50,
            )
            return r.get("events", [])
        except (MoodleError, MoodleUnavailableError):
            return self.last_calendar_events

    async def send_reminders(self, entities: dict[str, Entity]) -> None:
        hours = self.s.reminder_hours
        if not hours:
            return
        now = int(time.time())
        muted = set(self.st.muted())
        for it in self.deadline_items(entities, self.last_calendar_events, max(hours) * 3600, now):
            if it.get("done") or it.get("course_id") in muted:
                continue
            left = it["ts"] - now
            applicable = [h for h in hours if left <= h * 3600]
            if not applicable:
                continue
            h = min(applicable)
            key = f"{it['key']}:{it['ts']}:{h}"
            if self.st.reminder_sent(key):
                continue
            await self.n.send(format_reminder(it, max(1, round(left / 3600)), self.s.tz))
            for hh in applicable:
                self.st.mark_reminder(f"{it['key']}:{it['ts']}:{hh}")
