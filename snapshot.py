"""Сбор данных из Moodle и нормализация в плоский снапшот сущностей."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable

from models import Entity
from moodle_client import MoodleClient, MoodleError, MoodleUnavailableError, TokenInvalidError

log = logging.getLogger(__name__)

# ------------------------------------------------------------------ нормализация

_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<\s*(br|/p|/div|/li|/h\d)\s*/?>", re.I)
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_NL_RE = re.compile(r"\n\s*\n+")
_TOKEN_RE = re.compile(r"([?&])(token|wstoken)=[^&#\s\"']*&?", re.I)


def strip_token(url: str | None) -> str:
    """Убирает токен из URL и превращает webservice/pluginfile в обычную ссылку для браузера."""
    if not url:
        return ""
    url = _TOKEN_RE.sub(lambda m: m.group(1), url)
    url = url.replace("/webservice/pluginfile.php", "/pluginfile.php")
    return url.rstrip("?&")


def html_to_text(value: Any, limit: int | None = None) -> str:
    if value is None:
        return ""
    s = str(value)
    s = _BR_RE.sub("\n", s)
    s = _TAG_RE.sub("", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = _TOKEN_RE.sub(lambda m: m.group(1), s)
    s = _WS_RE.sub(" ", s)
    s = "\n".join(line.strip() for line in s.split("\n"))
    s = _NL_RE.sub("\n\n", s).strip()
    if limit and len(s) > limit:
        s = s[:limit].rstrip() + "…"
    return s


def _num(value: Any) -> Any:
    """Числа приводим к коротким, чтобы 85.00000 и 85.0 не давали ложных изменений."""
    if value is None or value == "":
        return None
    try:
        f = round(float(value), 4)
    except (TypeError, ValueError):
        return value
    return int(f) if f.is_integer() else f


def _file(f: dict) -> dict:
    return {
        "filename": f.get("filename", ""),
        "filepath": f.get("filepath", "/") or "/",
        "filesize": f.get("filesize", 0),
        "timemodified": f.get("timemodified", 0),
    }


# --------------------------------------------------------------------- результат

@dataclass
class CollectResult:
    entities: dict[str, Entity] = field(default_factory=dict)
    ok_scopes: set[str] = field(default_factory=set)
    # для впервые увиденных областей: сущности новее cutoff всё-таки считаются новыми
    baseline_cutoffs: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    courses: list[dict] = field(default_factory=list)
    calendar_events: list[dict] = field(default_factory=list)
    calendar_ok: bool = False

    def add(self, e: Entity) -> None:
        self.entities[e.key] = e


# ---------------------------------------------------------------------- сборщик

class Collector:
    def __init__(
        self,
        client: MoodleClient,
        old: dict[str, Entity] | None = None,
        known_scopes: set[str] | None = None,
        *,
        discussions_per_forum: int = 10,
        notifications_limit: int = 30,
    ) -> None:
        self.c = client
        self.base = client.base_url
        self.old = old or {}
        self.known = known_scopes or set()
        self.discussions_per_forum = discussions_per_forum
        self.notifications_limit = notifications_limit
        self.r = CollectResult()
        self.course_names: dict[int, str] = {}

    # ----------------------------------------------------------- utils

    def mod_url(self, modname: str | None, cmid: Any) -> str:
        if modname and cmid:
            return f"{self.base}/mod/{modname}/view.php?id={cmid}"
        return self.base

    def course_url(self, cid: int) -> str:
        return f"{self.base}/course/view.php?id={cid}"

    async def _safe(self, label: str, coro: Awaitable) -> Any:
        try:
            return await coro
        except TokenInvalidError:
            raise
        except MoodleError as e:
            self.r.errors.append(f"{label}: {e.errorcode}")
            log.warning("%s: Moodle error %s %s", label, e.errorcode, e.message[:200])
        except MoodleUnavailableError as e:
            self.r.errors.append(f"{label}: недоступно")
            log.warning("%s: %s", label, e)
        except Exception as e:  # noqa: BLE001 — один сломанный курс не должен ронять цикл
            self.r.errors.append(f"{label}: {type(e).__name__}")
            log.exception("%s: неожиданная ошибка", label)
        return None

    def _cname(self, cid: int) -> str:
        return self.course_names.get(cid, str(cid))

    # ------------------------------------------------------------ main

    async def collect(self) -> CollectResult:
        uid = self.c.userid
        courses = await self.c.call("core_enrol_get_users_courses", userid=uid)
        if not isinstance(courses, list):
            raise MoodleError("badresponse", "core_enrol_get_users_courses: не список")
        self.r.courses = courses
        for c in courses:
            cid = int(c["id"])
            self.course_names[cid] = c.get("fullname") or c.get("shortname") or str(cid)
            self.r.add(Entity(
                key=f"course:{cid}", kind="course", scope="courses", course_id=cid,
                title=self.course_names[cid], url=self.course_url(cid),
                data={
                    "fullname": c.get("fullname"),
                    "shortname": c.get("shortname"),
                    "visible": c.get("visible", 1),
                    "enddate": c.get("enddate"),
                    "lastaccess": c.get("lastaccess"),   # шум, отфильтруется differ'ом
                },
            ))
        if not courses:
            # пустой ответ — не повод считать, что нас отписали от всего
            self.r.errors.append("курсы: пустой список")
            return self.r
        self.r.ok_scopes.add("courses")

        cids = sorted(self.course_names)
        tasks = []
        for cid in cids:
            tasks.append(self._safe(f"{self._cname(cid)} / контент", self.contents(cid)))
            tasks.append(self._safe(f"{self._cname(cid)} / оценки", self.grades(cid)))
        tasks += [
            self._safe("задания", self.assignments(cids)),
            self._safe("квизы", self.quizzes(cids)),
            self._safe("форумы", self.forums(cids)),
            self._safe("уведомления", self.notifications()),
            self._safe("календарь", self.calendar()),
        ]
        await asyncio.gather(*tasks)
        return self.r

    # --------------------------------------------------------- content

    async def contents(self, cid: int) -> None:
        if not self.c.has("core_course_get_contents"):
            return
        sections = await self.c.call("core_course_get_contents", courseid=cid)
        if not isinstance(sections, list):
            raise MoodleError("badresponse", "contents: не список")
        scope = f"contents:{cid}"
        for s in sections:
            num = s.get("section", 0)
            sid = s["id"]
            self.r.add(Entity(
                key=f"section:{sid}", kind="section", scope=scope, course_id=cid,
                title=s.get("name") or f"Секция {num}",
                url=f"{self.course_url(cid)}#section-{num}",
                data={
                    "name": s.get("name"),
                    "summary": html_to_text(s.get("summary"), 2000),
                    "visible": s.get("visible", 1),
                    "uservisible": s.get("uservisible", True),
                    "number": num,
                },
            ))
            for m in s.get("modules") or []:
                cmid = m["id"]
                modname = m.get("modname")
                murl = strip_token(m.get("url")) or self.mod_url(modname, cmid)
                data = {
                    "name": m.get("name"),
                    "modname": modname,
                    "visible": m.get("visible", 1),
                    "uservisible": m.get("uservisible", True),
                    "visibleoncoursepage": m.get("visibleoncoursepage", 1),
                    "section_id": sid,
                    "section_name": s.get("name"),
                    "description": html_to_text(m.get("description"), 2000),
                    "dates": [
                        {"label": d.get("label"), "timestamp": d.get("timestamp")}
                        for d in (m.get("dates") or [])
                    ],
                }
                for f in m.get("contents") or []:
                    if f.get("type") == "url" and modname == "url":
                        data["externalurl"] = strip_token(f.get("fileurl"))
                self.r.add(Entity(
                    key=f"module:{cmid}", kind="module", scope=scope, course_id=cid,
                    title=m.get("name") or modname or str(cmid), url=murl, data=data,
                ))
                for f in m.get("contents") or []:
                    if f.get("type") != "file":
                        continue
                    fd = _file(f)
                    fd["module"] = m.get("name")
                    fd["mimetype"] = f.get("mimetype")
                    self.r.add(Entity(
                        key=f"file:{cmid}:{fd['filepath']}{fd['filename']}", kind="file", scope=scope,
                        course_id=cid, title=fd["filename"],
                        url=strip_token(f.get("fileurl")) or murl, data=fd,
                    ))
        self.r.ok_scopes.add(scope)

    # ---------------------------------------------------------- grades

    async def grades(self, cid: int) -> None:
        if not self.c.has("gradereport_user_get_grade_items"):
            return
        r = await self.c.call("gradereport_user_get_grade_items", courseid=cid, userid=self.c.userid)
        usergrades = (r or {}).get("usergrades") if isinstance(r, dict) else None
        if not usergrades:
            raise MoodleError("badresponse", "grade items: пусто")
        scope = f"grades:{cid}"
        for gi in usergrades[0].get("gradeitems") or []:
            itemtype = gi.get("itemtype")
            if itemtype == "category":
                continue  # промежуточные итоги категорий меняются вслед за каждой оценкой — шум
            kind = "coursegrade" if itemtype == "course" else "grade"
            cmid = gi.get("cmid")
            mod = gi.get("itemmodule")
            url = (
                self.mod_url(mod, cmid) if (cmid and mod)
                else f"{self.base}/grade/report/user/index.php?id={cid}"
            )
            self.r.add(Entity(
                key=f"grade:{gi['id']}", kind=kind, scope=scope, course_id=cid,
                title=gi.get("itemname") or ("Итог курса" if kind == "coursegrade" else f"Item {gi['id']}"),
                url=url,
                data={
                    "itemname": gi.get("itemname"),
                    "itemmodule": mod,
                    "cmid": cmid,
                    "graderaw": _num(gi.get("graderaw")),
                    "gradeformatted": (gi.get("gradeformatted") or "").strip() or None,
                    "grademin": _num(gi.get("grademin")),
                    "grademax": _num(gi.get("grademax")),
                    "percentageformatted": gi.get("percentageformatted"),
                    "lettergradeformatted": gi.get("lettergradeformatted"),
                    "rangeformatted": gi.get("rangeformatted"),
                    "feedback": html_to_text(gi.get("feedback"), 3000),
                    "gradeishidden": gi.get("gradeishidden", False),
                    "locked": gi.get("locked", False),
                    "weightformatted": gi.get("weightformatted"),
                    "gradedategraded": gi.get("gradedategraded"),
                },
            ))
        self.r.ok_scopes.add(scope)

    # ----------------------------------------------------- assignments

    async def assignments(self, cids: list[int]) -> None:
        if not self.c.has("mod_assign_get_assignments"):
            return
        r = await self.c.call("mod_assign_get_assignments", courseids=cids)
        bad = {int(w.get("itemid", 0)) for w in r.get("warnings", []) if w.get("item") == "course"}
        assigns: list[tuple[int, dict]] = []
        for course in r.get("courses", []):
            cid = int(course["id"])
            for a in course.get("assignments") or []:
                assigns.append((cid, a))
                self.r.add(Entity(
                    key=f"assign:{a['id']}", kind="assign", scope=f"assign:{cid}", course_id=cid,
                    title=a.get("name") or f"Assignment {a['id']}",
                    url=self.mod_url("assign", a.get("cmid")),
                    data={
                        "name": a.get("name"),
                        "cmid": a.get("cmid"),
                        "duedate": a.get("duedate") or 0,
                        "allowsubmissionsfromdate": a.get("allowsubmissionsfromdate") or 0,
                        "cutoffdate": a.get("cutoffdate") or 0,
                        "intro": html_to_text(a.get("intro"), 3000),
                        "introattachments": [_file(f) for f in a.get("introattachments") or []],
                        "nosubmissions": a.get("nosubmissions", 0),
                        "timemodified": a.get("timemodified"),
                    },
                ))
        for cid in cids:
            if cid not in bad:
                self.r.ok_scopes.add(f"assign:{cid}")

        if self.c.has("mod_assign_get_submission_status"):
            await asyncio.gather(*[
                self._safe(f"{self._cname(cid)} / сдача «{a.get('name')}»", self.submission(cid, a))
                for cid, a in assigns
            ])

    async def submission(self, cid: int, a: dict) -> None:
        r = await self.c.call("mod_assign_get_submission_status", assignid=a["id"])
        if not isinstance(r, dict):
            raise MoodleError("badresponse", "submission status: не объект")
        la = r.get("lastattempt") or {}
        sub = la.get("submission") or la.get("teamsubmission") or {}
        fb = r.get("feedback") or {}
        comments: list[str] = []
        files: list[dict] = []
        for p in fb.get("plugins") or []:
            for ef in p.get("editorfields") or []:
                t = html_to_text(ef.get("text"), 3000)
                if t:
                    comments.append(t)
            for fa in p.get("fileareas") or []:
                for f in fa.get("files") or []:
                    files.append(_file(f))
        scope = f"submission:{a['id']}"
        self.r.add(Entity(
            key=f"submission:{a['id']}", kind="submission", scope=scope, course_id=cid,
            title=a.get("name") or f"Assignment {a['id']}",
            url=self.mod_url("assign", a.get("cmid")),
            data={
                "cmid": a.get("cmid"),
                "status": sub.get("status") or "new",
                "gradingstatus": la.get("gradingstatus"),
                "extensionduedate": la.get("extensionduedate") or 0,
                "locked": bool(la.get("locked")),
                "attemptnumber": sub.get("attemptnumber"),
                "grade": html_to_text(fb.get("gradefordisplay")) or None,
                "feedback_comments": "\n\n".join(comments),
                "feedback_files": files,
                "submitted_at": sub.get("timemodified"),
                "gradeddate": fb.get("gradeddate"),
            },
        ))
        self.r.ok_scopes.add(scope)

    # --------------------------------------------------------- quizzes

    async def quizzes(self, cids: list[int]) -> None:
        if not self.c.has("mod_quiz_get_quizzes_by_courses"):
            return
        r = await self.c.call("mod_quiz_get_quizzes_by_courses", courseids=cids)
        bad = {int(w.get("itemid", 0)) for w in r.get("warnings", []) if w.get("item") == "course"}
        qs = r.get("quizzes") or []
        for q in qs:
            cid = int(q["course"])
            self.r.add(Entity(
                key=f"quiz:{q['id']}", kind="quiz", scope=f"quiz:{cid}", course_id=cid,
                title=q.get("name") or f"Quiz {q['id']}",
                url=self.mod_url("quiz", q.get("coursemodule")),
                data={
                    "name": q.get("name"),
                    "cmid": q.get("coursemodule"),
                    "timeopen": q.get("timeopen") or 0,
                    "timeclose": q.get("timeclose") or 0,
                    "timelimit": q.get("timelimit") or 0,
                    "attempts": q.get("attempts"),
                    "grade": _num(q.get("grade")),
                    "intro": html_to_text(q.get("intro"), 3000),
                },
            ))
        for cid in cids:
            if cid not in bad:
                self.r.ok_scopes.add(f"quiz:{cid}")
        if self.c.has("mod_quiz_get_user_attempts"):
            await asyncio.gather(*[
                self._safe(f"{self._cname(int(q['course']))} / попытки «{q.get('name')}»", self.quiz_grade(q))
                for q in qs
            ])

    async def quiz_grade(self, q: dict) -> None:
        cid = int(q["course"])
        att = await self.c.call(
            "mod_quiz_get_user_attempts", quizid=q["id"], userid=self.c.userid, status="all", includepreviews=0
        )
        attempts = [
            {
                "attempt": a.get("attempt"),
                "state": a.get("state"),
                "sumgrades": _num(a.get("sumgrades")),
                "timefinish": a.get("timefinish") or 0,
            }
            for a in (att or {}).get("attempts", [])
            if not a.get("preview")
        ]
        grade = None
        if self.c.has("mod_quiz_get_user_best_grade"):
            try:
                best = await self.c.call("mod_quiz_get_user_best_grade", quizid=q["id"])
                if best.get("hasgrade"):
                    grade = _num(best.get("grade"))
            except MoodleError as e:
                if isinstance(e, TokenInvalidError):
                    raise
        if grade is None:
            finished = [a["sumgrades"] for a in attempts if a["state"] == "finished" and a["sumgrades"] is not None]
            sumgrades = _num(q.get("sumgrades"))
            if finished and sumgrades:
                grade = _num(max(finished) / float(sumgrades) * float(q.get("grade") or 0))
        scope = f"quizattempts:{q['id']}"
        self.r.add(Entity(
            key=f"quizgrade:{q['id']}", kind="quizgrade", scope=scope, course_id=cid,
            title=q.get("name") or f"Quiz {q['id']}",
            url=self.mod_url("quiz", q.get("coursemodule")),
            data={
                "grade": grade,
                "maxgrade": _num(q.get("grade")),
                "attempts": attempts,
                "cmid": q.get("coursemodule"),
            },
        ))
        self.r.ok_scopes.add(scope)

    # ---------------------------------------------------------- forums

    async def forums(self, cids: list[int]) -> None:
        if not self.c.has("mod_forum_get_forums_by_courses"):
            return
        forums = await self.c.call("mod_forum_get_forums_by_courses", courseids=cids)
        if not isinstance(forums, list):
            raise MoodleError("badresponse", "forums: не список")
        for f in forums:
            cid = int(f["course"])
            self.r.add(Entity(
                key=f"forum:{f['id']}", kind="forum", scope=f"forums:{cid}", course_id=cid,
                title=f.get("name") or "Forum",
                url=self.mod_url("forum", f.get("cmid")),
                data={"name": f.get("name"), "type": f.get("type"), "intro": html_to_text(f.get("intro"), 2000)},
            ))
        for cid in cids:
            self.r.ok_scopes.add(f"forums:{cid}")
        await asyncio.gather(*[
            self._safe(f"{self._cname(int(f['course']))} / форум «{f.get('name')}»", self.discussions(f))
            for f in forums
        ])

    def _posts_fn(self) -> str | None:
        for fn in ("mod_forum_get_discussion_posts", "mod_forum_get_forum_discussion_posts"):
            if self.c.has(fn):
                return fn
        return None

    async def discussions(self, f: dict) -> None:
        cid = int(f["course"])
        n = self.discussions_per_forum
        if self.c.has("mod_forum_get_forum_discussions"):
            r = await self.c.call("mod_forum_get_forum_discussions", forumid=f["id"], page=0, perpage=n)
        elif self.c.has("mod_forum_get_forum_discussions_paginated"):
            r = await self.c.call(
                "mod_forum_get_forum_discussions_paginated",
                forumid=f["id"], sortby="timemodified", sortdirection="DESC", page=0, perpage=n,
            )
        else:
            return
        posts_fn = self._posts_fn()
        to_fetch: list[tuple[int, int | None]] = []
        for d in (r or {}).get("discussions", []):
            did = int(d.get("discussion") or d["id"])
            key = f"discussion:{did}"
            data = {
                "subject": d.get("name") or d.get("subject"),
                "author": d.get("userfullname"),
                "created": d.get("created"),
                "message": html_to_text(d.get("message"), 1500),
                "timemodified": d.get("timemodified"),
                "numreplies": d.get("numreplies"),
                "forum_type": f.get("type"),
                "forum_name": f.get("name"),
                "pinned": bool(d.get("pinned")),
            }
            if not posts_fn:
                # постов не достать — тогда хотя бы число ответов считаем изменением
                data["replies"] = d.get("numreplies")
            self.r.add(Entity(
                key=key, kind="discussion", scope=f"discussions:{f['id']}", course_id=cid,
                title=data["subject"] or f"Discussion {did}",
                url=f"{self.base}/mod/forum/discuss.php?d={did}", data=data,
            ))
            old = self.old.get(key)
            if posts_fn and old is not None and (
                old.data.get("timemodified") != data["timemodified"]
                or old.data.get("numreplies") != data["numreplies"]
            ):
                to_fetch.append((did, old.data.get("timemodified")))
        self.r.ok_scopes.add(f"discussions:{f['id']}")
        await asyncio.gather(*[
            self._safe(f"{self._cname(cid)} / посты {did}", self.posts(cid, did, cutoff, posts_fn))
            for did, cutoff in to_fetch
        ])

    async def posts(self, cid: int, did: int, cutoff: int | None, fn: str) -> None:
        if fn == "mod_forum_get_discussion_posts":
            r = await self.c.call(fn, discussionid=did, sortby="created", sortdirection="ASC")
        else:
            r = await self.c.call(fn, discussionid=did)
        scope = f"posts:{did}"
        for p in (r or {}).get("posts", []):
            author = p.get("author", {}).get("fullname") if isinstance(p.get("author"), dict) else p.get("userfullname")
            created = p.get("timecreated") or p.get("created")
            self.r.add(Entity(
                key=f"post:{p['id']}", kind="post", scope=scope, course_id=cid,
                title=p.get("subject") or "",
                url=f"{self.base}/mod/forum/discuss.php?d={did}#p{p['id']}",
                data={
                    "subject": p.get("subject"),
                    "author": author,
                    "created": created,
                    "message": html_to_text(p.get("message"), 2000),
                    "parent": p.get("parentid", p.get("parent")),
                    "discussion": did,
                },
            ))
        if scope not in self.known and cutoff:
            self.r.baseline_cutoffs[scope] = int(cutoff)
        self.r.ok_scopes.add(scope)

    # --------------------------------------------------- notifications

    async def notifications(self) -> None:
        uid = self.c.userid
        lim = self.notifications_limit
        items: list[dict] = []
        if self.c.has("message_popup_get_popup_notifications"):
            r = await self.c.call(
                "message_popup_get_popup_notifications", useridto=uid, newestfirst=1, limit=lim, offset=0
            )
            items = r.get("notifications", [])
        elif self.c.has("core_message_get_messages"):
            for read in (0, 1):
                r = await self.c.call(
                    "core_message_get_messages",
                    useridto=uid, type="notifications", read=read, newestfirst=1, limitfrom=0, limitnum=lim,
                )
                items += r.get("messages", [])
        else:
            return
        for n in items:
            cid = 0
            try:
                cd = json.loads(n.get("customdata") or "{}")
                cid = int(cd.get("courseid") or 0) if isinstance(cd, dict) else 0
            except (ValueError, TypeError):
                pass
            text = html_to_text(
                n.get("fullmessagehtml") or n.get("text") or n.get("fullmessage") or n.get("smallmessage"), 1500
            )
            self.r.add(Entity(
                key=f"notification:{n['id']}", kind="notification", scope="notifications", course_id=cid,
                title=html_to_text(n.get("subject")) or "Уведомление",
                url=strip_token(n.get("contexturl"))
                or f"{self.base}/message/output/popup/notifications.php?notificationid={n['id']}",
                data={
                    "subject": html_to_text(n.get("subject")),
                    "text": text,
                    "timecreated": n.get("timecreated"),
                    "component": n.get("component"),
                    "eventtype": n.get("eventtype"),
                    "contexturlname": n.get("contexturlname"),
                    "read": n.get("read"),
                },
            ))
        self.r.ok_scopes.add("notifications")

    # -------------------------------------------------------- calendar

    async def calendar(self) -> None:
        if not self.c.has("core_calendar_get_action_events_by_timesort"):
            return
        now = int(time.time())
        r = await self.c.call(
            "core_calendar_get_action_events_by_timesort",
            timesortfrom=now - 86400, timesortto=now + 30 * 86400, limitnum=50,
        )
        events = r.get("events", []) if isinstance(r, dict) else []
        self.r.calendar_events = events
        self.r.calendar_ok = True
        for e in events:
            if e.get("modulename") in ("assign", "quiz"):
                continue  # их даты уже отслеживаются через assign/quiz
            course = e.get("course") or {}
            cid = int(course.get("id") or e.get("courseid") or 0)
            self.r.add(Entity(
                key=f"calendar:{e['id']}", kind="calendar", scope="calendar", course_id=cid,
                title=e.get("name") or "Событие",
                url=strip_token(e.get("url")) or f"{self.base}/calendar/view.php?view=upcoming",
                data={"name": e.get("name"), "timesort": e.get("timesort"), "modulename": e.get("modulename")},
            ))
        self.r.ok_scopes.add("calendar")
