#!/usr/bin/env python3
"""
Проверка, какие функции Moodle Web Services реально доступны с твоим токеном.

    python probe.py              # список функций + короткие smoke-тесты
    python probe.py --no-smoke   # только список функций из core_webservice_get_site_info

Берёт MOODLE_URL и MOODLE_TOKEN из окружения или из .env рядом со скриптом.
Зависимостей нет — только стандартная библиотека.

В конце печатает блок «ОТЧЁТ ДЛЯ ПЕРЕДАЧИ» — в нём нет токена, имени и содержимого
курсов, только доступность функций и количества. Его и нужно прислать.
Полный список функций дополнительно сохраняется в probe_report.json (в .gitignore).
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# функция -> (приоритет, зачем нужна)
WANTED: dict[str, tuple[str, str]] = {
    # базовое
    "core_webservice_get_site_info": ("required", "userid, список функций"),
    "core_enrol_get_users_courses": ("required", "мои курсы, запись/отписка"),
    "core_course_get_contents": ("required", "секции, модули, файлы"),
    # дешёвая предпроверка
    "core_course_get_updates_since": ("nice", "предпроверка изменений с момента T"),
    "core_course_check_updates": ("nice", "предпроверка изменений по модулям"),
    # оценки
    "gradereport_user_get_grade_items": ("important", "оценки + фидбэк по каждому item"),
    "gradereport_overview_get_course_grades": ("nice", "итоговые оценки по всем курсам (fallback)"),
    "gradereport_user_get_grades_table": ("nice", "fallback для оценок"),
    # задания
    "mod_assign_get_assignments": ("important", "задания: дедлайны, описание, файлы"),
    "mod_assign_get_submission_status": ("important", "статус сдачи + feedback"),
    # квизы
    "mod_quiz_get_quizzes_by_courses": ("important", "квизы: даты открытия/закрытия"),
    "mod_quiz_get_user_attempts": ("important", "попытки и их оценки"),
    "mod_quiz_get_user_best_grade": ("nice", "лучшая оценка за квиз"),
    "mod_quiz_get_quiz_feedback_for_grade": ("nice", "фидбэк за оценку квиза"),
    # форумы
    "mod_forum_get_forums_by_courses": ("important", "форумы и announcements"),
    "mod_forum_get_forum_discussions": ("important", "обсуждения (Moodle ≥ 3.7)"),
    "mod_forum_get_forum_discussions_paginated": ("nice", "обсуждения (старый API)"),
    "mod_forum_get_discussion_posts": ("important", "посты в обсуждении (Moodle ≥ 3.7)"),
    "mod_forum_get_forum_discussion_posts": ("nice", "посты (старый API)"),
    # уведомления
    "message_popup_get_popup_notifications": ("important", "колокольчик"),
    "core_message_get_messages": ("nice", "уведомления (fallback, type=notifications)"),
    "message_popup_get_unread_popup_notification_count": ("nice", "кол-во непрочитанных"),
    # календарь
    "core_calendar_get_action_events_by_timesort": ("important", "ближайшие дедлайны"),
    "core_calendar_get_calendar_upcoming_view": ("nice", "дедлайны (fallback)"),
    "core_calendar_get_calendar_events": ("nice", "события календаря (fallback)"),
    # разное, может пригодиться для описаний модулей
    "core_course_get_courses_by_field": ("nice", "метаданные курсов"),
    "core_course_get_course_module": ("nice", "детали модуля"),
    "mod_resource_get_resources_by_courses": ("nice", "описания файлов-ресурсов"),
    "mod_page_get_pages_by_courses": ("nice", "содержимое страниц"),
    "mod_folder_get_folders_by_courses": ("nice", "описания папок"),
    "mod_url_get_urls_by_courses": ("nice", "ссылки"),
    "mod_label_get_labels_by_courses": ("nice", "метки (labels)"),
}

PRIORITY_ICON = {"required": "🔴", "important": "🟠", "nice": "⚪"}


# --------------------------------------------------------------------------- utils

def read_env_file(path: Path = HERE / ".env") -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def flatten(params: dict, prefix: str = "") -> list[tuple[str, str]]:
    """Moodle REST ждёт массивы как a[0]=x, объекты как a[0][name]=x."""
    out: list[tuple[str, str]] = []
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            out.extend(flatten(value, name))
        elif isinstance(value, (list, tuple)):
            out.extend(flatten({i: v for i, v in enumerate(value)}, name))
        elif isinstance(value, bool):
            out.append((name, "1" if value else "0"))
        elif value is None:
            continue
        else:
            out.append((name, str(value)))
    return out


class MoodleError(Exception):
    def __init__(self, errorcode: str, message: str):
        super().__init__(f"{errorcode}: {message}")
        self.errorcode = errorcode
        self.message = message


def call(base_url: str, token: str, wsfunction: str, **params) -> object:
    data = [
        ("wstoken", token),
        ("wsfunction", wsfunction),
        ("moodlewsrestformat", "json"),
        *flatten(params),
    ]
    req = urllib.request.Request(
        f"{base_url}/webservice/rest/server.php",
        data=urllib.parse.urlencode(data).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "moodle-notify-bot/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=40) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if isinstance(payload, dict) and "exception" in payload:
        raise MoodleError(payload.get("errorcode", "?"), payload.get("message", ""))
    return payload


# ------------------------------------------------------------------- smoke tests

def smoke_tests(base_url: str, token: str, userid: int, available: set[str]) -> list[str]:
    """Пробные вызовы. Возвращаем только статусы и количества — без содержимого."""
    lines: list[str] = []

    def run(label: str, fn: str, summarize, **params):
        if fn not in available:
            lines.append(f"  ⏭  {label}: функция недоступна")
            return None
        t0 = time.monotonic()
        try:
            res = call(base_url, token, fn, **params)
        except MoodleError as e:
            lines.append(f"  ❌ {label}: {e.errorcode} — {e.message[:120]}")
            return None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            lines.append(f"  ❌ {label}: сеть/ответ — {type(e).__name__}")
            return None
        dt = time.monotonic() - t0
        try:
            summary = summarize(res)
        except Exception as e:  # noqa: BLE001
            summary = f"ответ получен, но формат неожиданный ({type(e).__name__})"
        lines.append(f"  ✅ {label}: {summary} [{dt:.1f}s]")
        return res

    courses = run(
        "курсы",
        "core_enrol_get_users_courses",
        lambda r: f"{len(r)} курсов",
        userid=userid,
    ) or []
    course_ids = [c["id"] for c in courses if isinstance(c, dict) and "id" in c]

    # для детальных тестов берём курс, где больше всего «жизни»: последний по времени доступа
    test_course = None
    if courses:
        test_course = max(courses, key=lambda c: (c.get("lastaccess") or 0, c.get("id", 0)))["id"]

    if test_course is not None:
        run(
            "содержимое курса",
            "core_course_get_contents",
            lambda r: f"{len(r)} секций, "
            f"{sum(len(s.get('modules', [])) for s in r)} модулей, "
            f"{sum(len(m.get('contents', []) or []) for s in r for m in s.get('modules', []))} файлов",
            courseid=test_course,
        )
        run(
            "updates_since",
            "core_course_get_updates_since",
            lambda r: f"{len(r.get('instances', []))} обновлённых инстансов за 7 дней",
            courseid=test_course,
            since=int(time.time()) - 7 * 86400,
        )
        run(
            "оценки (grade items)",
            "gradereport_user_get_grade_items",
            lambda r: f"{sum(len(g.get('gradeitems', [])) for g in r.get('usergrades', []))} grade items",
            courseid=test_course,
            userid=userid,
        )

    run(
        "итоговые оценки (overview)",
        "gradereport_overview_get_course_grades",
        lambda r: f"{len(r.get('grades', []))} курсов с оценкой",
        userid=userid,
    )

    if course_ids:
        assigns = run(
            "задания",
            "mod_assign_get_assignments",
            lambda r: f"{sum(len(c.get('assignments', [])) for c in r.get('courses', []))} заданий",
            courseids=course_ids,
        )
        if assigns:
            first = next(
                (a for c in assigns.get("courses", []) for a in c.get("assignments", [])), None
            )
            if first:
                run(
                    "статус сдачи",
                    "mod_assign_get_submission_status",
                    lambda r: "lastattempt=" + ("есть" if r.get("lastattempt") else "нет")
                    + ", feedback=" + ("есть" if r.get("feedback") else "нет"),
                    assignid=first["id"],
                )
        quizzes = run(
            "квизы",
            "mod_quiz_get_quizzes_by_courses",
            lambda r: f"{len(r.get('quizzes', []))} квизов",
            courseids=course_ids,
        )
        if quizzes and quizzes.get("quizzes"):
            run(
                "попытки квиза",
                "mod_quiz_get_user_attempts",
                lambda r: f"{len(r.get('attempts', []))} попыток",
                quizid=quizzes["quizzes"][0]["id"],
                status="all",
                includepreviews=0,
            )
        forums = run(
            "форумы",
            "mod_forum_get_forums_by_courses",
            lambda r: f"{len(r)} форумов",
            courseids=course_ids,
        )
        if forums:
            fid = forums[0]["id"]
            if "mod_forum_get_forum_discussions" in available:
                run(
                    "обсуждения",
                    "mod_forum_get_forum_discussions",
                    lambda r: f"{len(r.get('discussions', []))} обсуждений (стр. 1)",
                    forumid=fid,
                    perpage=5,
                )
            else:
                run(
                    "обсуждения (старый API)",
                    "mod_forum_get_forum_discussions_paginated",
                    lambda r: f"{len(r.get('discussions', []))} обсуждений (стр. 1)",
                    forumid=fid,
                    perpage=5,
                )

    run(
        "колокольчик",
        "message_popup_get_popup_notifications",
        lambda r: f"{len(r.get('notifications', []))} уведомлений, unread={r.get('unreadcount')}",
        useridto=userid,
        limit=20,
    )
    run(
        "уведомления (core_message_get_messages)",
        "core_message_get_messages",
        lambda r: f"{len(r.get('messages', []))} уведомлений",
        useridto=userid,
        type="notifications",
        read=2,  # 2 = все (поддерживается с Moodle 4.0; на старых будет ошибка — это ок)
        limitnum=20,
    )
    now = int(time.time())
    run(
        "дедлайны (action events)",
        "core_calendar_get_action_events_by_timesort",
        lambda r: f"{len(r.get('events', []))} событий на 14 дней",
        timesortfrom=now,
        timesortto=now + 14 * 86400,
        limitnum=50,
    )
    return lines


# --------------------------------------------------------------------------- main

def main() -> int:
    env = read_env_file()
    base_url = (os.environ.get("MOODLE_URL") or env.get("MOODLE_URL") or "https://moodle.nu.edu.kz").rstrip("/")
    token = os.environ.get("MOODLE_TOKEN") or env.get("MOODLE_TOKEN") or ""
    if not token:
        print("❌ Нет MOODLE_TOKEN. Сначала запусти: python get_token.py")
        return 2

    print(f"Moodle: {base_url}")
    try:
        info = call(base_url, token, "core_webservice_get_site_info")
    except MoodleError as e:
        print(f"❌ {e.errorcode}: {e.message}")
        if e.errorcode in ("invalidtoken", "accessexception"):
            print("   Токен недействителен или протух — получи новый через get_token.py")
        return 1
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"❌ Не достучаться до Moodle: {e}")
        return 1

    assert isinstance(info, dict)
    userid = info["userid"]
    available = {f["name"] for f in info.get("functions", [])}

    print(f"Пользователь: {info.get('fullname')} (userid={userid})")
    print(f"Сайт: {info.get('sitename')} | Moodle {info.get('release')} | version {info.get('version')}")
    print(f"Доступно функций: {len(available)}\n")

    report_lines = [
        "===== ОТЧЁТ ДЛЯ ПЕРЕДАЧИ (без токена и личных данных) =====",
        f"Moodle release: {info.get('release')} | version: {info.get('version')}",
        f"siteurl совпадает с MOODLE_URL: {str(info.get('siteurl', '')).rstrip('/') == base_url}",
        f"Всего функций: {len(available)}",
        "",
        "Нужные функции:",
    ]
    for fn, (prio, why) in WANTED.items():
        mark = "✅" if fn in available else "❌"
        report_lines.append(f"  {mark} {PRIORITY_ICON[prio]} {fn} — {why}")

    if "--no-smoke" not in sys.argv:
        report_lines += ["", "Smoke-тесты:"]
        report_lines += smoke_tests(base_url, token, userid, available)

    extra = sorted(
        f for f in available
        if f not in WANTED and f.startswith(("mod_", "gradereport_", "core_course", "core_grades", "message_", "core_calendar"))
    )
    report_lines += ["", f"Прочие потенциально полезные функции ({len(extra)}):"]
    report_lines += [f"  · {f}" for f in extra]
    report_lines.append("===== КОНЕЦ ОТЧЁТА =====")

    print("\n".join(report_lines))

    out = HERE / "probe_report.json"
    out.write_text(
        json.dumps(
            {
                "release": info.get("release"),
                "version": info.get("version"),
                "siteurl": info.get("siteurl"),
                "functions": sorted(available),
                "wanted": {fn: fn in available for fn in WANTED},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nПолный список функций сохранён в {out.name}")
    legend = "Легенда: 🔴 обязательно, 🟠 важно, ⚪ fallback/дополнительно"
    print(legend)
    return 0


if __name__ == "__main__":
    sys.exit(main())
