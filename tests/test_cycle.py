"""Сквозной тест: Monitor + Collector на фейковом Moodle через httpx.MockTransport."""
import asyncio
import copy
import time
import urllib.parse

import httpx

from config import Settings
from moodle_client import MoodleClient
from monitor import Monitor
from storage import Storage

NOW = int(time.time())

FUNCS = [
    "core_webservice_get_site_info", "core_enrol_get_users_courses", "core_course_get_contents",
    "gradereport_user_get_grade_items", "mod_assign_get_assignments", "mod_assign_get_submission_status",
    "mod_quiz_get_quizzes_by_courses", "mod_quiz_get_user_attempts", "mod_forum_get_forums_by_courses",
    "mod_forum_get_forum_discussions", "mod_forum_get_discussion_posts",
    "message_popup_get_popup_notifications", "core_calendar_get_action_events_by_timesort",
]


def base_state():
    return {
        "token": "t" * 32,
        "courses": [{"id": 1, "fullname": "CSCI 341 — Database Systems", "shortname": "CSCI 341",
                     "visible": 1, "lastaccess": 1}],
        "contents": {1: [{"id": 100, "section": 1, "name": "Week 1", "summary": "", "visible": 1, "modules": [
            {"id": 5, "name": "Lecture 1", "modname": "resource", "visible": 1, "uservisible": True,
             "url": "https://moodle.test/mod/resource/view.php?id=5",
             "completiondata": {"state": 0},
             "contents": [{"type": "file", "filename": "l1.pdf", "filepath": "/", "filesize": 100,
                           "timemodified": 1, "fileurl": "https://moodle.test/webservice/pluginfile.php/1/l1.pdf?token=SECRET"}]},
        ]}]},
        "grades": {1: [{"id": 10, "itemname": "Assignment 3", "itemtype": "mod", "itemmodule": "assign", "cmid": 77,
                        "graderaw": None, "gradeformatted": "-", "grademin": 0, "grademax": 100, "feedback": ""},
                       {"id": 11, "itemname": None, "itemtype": "course", "graderaw": None, "gradeformatted": "-",
                        "grademax": 100}]},
        "assignments": [{"id": 3, "cmid": 77, "name": "Assignment 3", "duedate": NOW + 2 * 3600,
                         "intro": "<p>Do it</p>", "introattachments": []}],
        "submission": {3: {"lastattempt": {"submission": {"status": "new"}, "gradingstatus": "notgraded"}}},
        "quizzes": [],
        "forums": [{"id": 8, "course": 1, "cmid": 88, "name": "Announcements", "type": "news"}],
        "discussions": {8: [{"id": 501, "discussion": 50, "name": "Welcome", "userfullname": "Prof",
                             "created": 10, "timemodified": 10, "numreplies": 0, "message": "Hi all"}]},
        "posts": {50: [{"id": 501, "subject": "Welcome", "message": "Hi all", "author": {"fullname": "Prof"},
                        "timecreated": 10, "parentid": 0}]},
        "notifications": [],
    }


class FakeMoodle:
    def __init__(self):
        self.state = base_state()
        self.fail = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = dict(urllib.parse.parse_qsl(request.content.decode()))
        fn = q["wsfunction"]
        s = self.state
        if q["wstoken"] != s["token"]:
            return httpx.Response(200, json={"exception": "x", "errorcode": "invalidtoken", "message": "Invalid token"})
        if fn in self.fail:
            return httpx.Response(200, json={"exception": "x", "errorcode": "boom", "message": "fail"})
        if fn == "core_webservice_get_site_info":
            r = {"userid": 42, "sitename": "NU", "release": "4.1", "functions": [{"name": f} for f in FUNCS]}
        elif fn == "core_enrol_get_users_courses":
            r = s["courses"]
        elif fn == "core_course_get_contents":
            r = s["contents"].get(int(q["courseid"]), [])
        elif fn == "gradereport_user_get_grade_items":
            r = {"usergrades": [{"gradeitems": s["grades"].get(int(q["courseid"]), [])}]}
        elif fn == "mod_assign_get_assignments":
            r = {"courses": [{"id": 1, "assignments": s["assignments"]}], "warnings": []}
        elif fn == "mod_assign_get_submission_status":
            r = s["submission"][int(q["assignid"])]
        elif fn == "mod_quiz_get_quizzes_by_courses":
            r = {"quizzes": s["quizzes"], "warnings": []}
        elif fn == "mod_forum_get_forums_by_courses":
            r = s["forums"]
        elif fn == "mod_forum_get_forum_discussions":
            r = {"discussions": s["discussions"].get(int(q["forumid"]), [])}
        elif fn == "mod_forum_get_discussion_posts":
            r = {"posts": s["posts"].get(int(q["discussionid"]), [])}
        elif fn == "message_popup_get_popup_notifications":
            r = {"notifications": s["notifications"], "unreadcount": 0}
        elif fn == "core_calendar_get_action_events_by_timesort":
            r = {"events": []}
        else:
            r = {"exception": "x", "errorcode": "nofunction", "message": fn}
        return httpx.Response(200, json=copy.deepcopy(r))


class Sink:
    def __init__(self):
        self.messages = []

    async def send(self, text):
        self.messages.append(text)


def make(tmp_path):
    fake = FakeMoodle()
    settings = Settings()
    settings.moodle_url = "https://moodle.test"
    settings.moodle_token = "t" * 32
    settings.data_dir = tmp_path
    settings.reminder_hours = (24, 3)
    client = MoodleClient(settings.moodle_url, settings.moodle_token,
                          transport=httpx.MockTransport(fake.handler), max_attempts=1)
    sink = Sink()
    mon = Monitor(settings, Storage(tmp_path / "db.sqlite3"), client, sink)
    return fake, mon, sink


def test_full_cycle(tmp_path):
    async def scenario():
        fake, mon, sink = make(tmp_path)

        # 1) baseline: одно итоговое сообщение + напоминание (дедлайн через 2 ч, не сдано)
        s = await mon.run_cycle()
        assert s.ok and s.baseline
        assert "Отслеживаю 1 курсов" in sink.messages[0]
        assert any("Дедлайн через" in m for m in sink.messages)
        sink.messages.clear()

        # 2) ничего не поменялось, кроме шума → тишина
        fake.state["courses"][0]["lastaccess"] = 999
        fake.state["contents"][1][0]["modules"][0]["completiondata"] = {"state": 1}
        fake.state["contents"][1][0]["modules"][0]["contents"][0]["fileurl"] += "x"
        s = await mon.run_cycle()
        assert s.ok and s.events == 0 and sink.messages == [], sink.messages

        # 3) реальные изменения
        st = fake.state
        st["grades"][1][0].update(graderaw=85, gradeformatted="85.00", feedback="<p>Good</p>")
        st["contents"][1][0]["modules"][0]["contents"][0].update(filesize=200, timemodified=2)
        st["submission"][3] = {"lastattempt": {"submission": {"status": "submitted"}, "gradingstatus": "graded"},
                               "feedback": {"gradefordisplay": "85.00 / 100.00",
                                            "plugins": [{"type": "comments", "editorfields": [{"text": "Nice"}]}]}}
        st["discussions"][8][0].update(timemodified=20, numreplies=1)
        st["posts"][50].append({"id": 502, "subject": "Re: Welcome", "message": "Thanks!",
                                "author": {"fullname": "Student"}, "timecreated": 20, "parentid": 501})
        st["notifications"].append({"id": 900, "subject": "Grade posted", "text": "Your grade", "timecreated": 20})
        s = await mon.run_cycle()
        text = "\n".join(sink.messages)
        assert s.events >= 4, text
        assert "📊" in text and "85.00/100" in text
        assert "📁 Файл обновлён" in text
        assert "💬 Новый пост" in text and "Thanks!" in text
        assert "🔔 Уведомление Moodle" in text
        assert "SECRET" not in text
        sink.messages.clear()

        # 4) ошибка API по контенту → модули не считаются удалёнными
        fake.fail.add("core_course_get_contents")
        s = await mon.run_cycle()
        assert s.ok and not any("❌" in m for m in sink.messages), sink.messages
        assert "module:5" in mon.st.load_entities()
        fake.fail.clear()

        # 5) модуль удалили (остался другой)
        st["contents"][1][0]["modules"].append({"id": 6, "name": "Lecture 2", "modname": "page", "visible": 1})
        await mon.run_cycle()
        assert any("🆕 Новый модуль" in m for m in sink.messages)
        sink.messages.clear()
        st["contents"][1][0]["modules"] = [m for m in st["contents"][1][0]["modules"] if m["id"] != 5]
        await mon.run_cycle()
        assert any("❌ Модуль удалён" in m for m in sink.messages), sink.messages
        sink.messages.clear()

        # 6) mute
        mon.st.mute(1, "CSCI")
        st["grades"][1][0].update(graderaw=90, gradeformatted="90.00")
        await mon.run_cycle()
        assert sink.messages == []
        mon.st.unmute()

        # 7) токен протух → одно предупреждение, потом восстановление
        fake.state["token"] = "n" * 32
        await mon.run_cycle()
        await mon.run_cycle()
        assert sum("Токен Moodle недействителен" in m for m in sink.messages) == 1
        fake.state["token"] = "t" * 32
        await mon.run_cycle()
        assert any("снова работает" in m for m in sink.messages)

        await mon.c.close()

    asyncio.run(scenario())
