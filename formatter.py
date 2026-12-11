"""События → HTML-сообщения для Telegram (с экранированием и разбиением по 4096)."""
from __future__ import annotations

import html
from collections import OrderedDict
from datetime import datetime
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from models import Entity, Event

TG_LIMIT = 4096
SAFE_LIMIT = 4000
BLOCK_LIMIT = 3600  # блок + заголовок группы гарантированно < 4096
TEXT_PREVIEW = 300

MODNAMES = {
    "assign": "Задание", "quiz": "Квиз", "resource": "Файл", "folder": "Папка", "url": "Ссылка",
    "page": "Страница", "forum": "Форум", "label": "Метка", "book": "Книга", "lesson": "Урок",
    "choice": "Опрос", "feedback": "Анкета", "workshop": "Взаимооценивание", "h5pactivity": "H5P",
    "scorm": "SCORM", "lti": "Внешний инструмент", "turnitintooltwo": "Turnitin", "zoom": "Zoom",
    "attendance": "Посещаемость", "glossary": "Глоссарий", "wiki": "Вики", "data": "База данных",
    "chat": "Чат", "survey": "Опрос", "imscp": "IMS-пакет", "bigbluebuttonbn": "BigBlueButton",
}

FIELD_LABELS = {
    "gradeformatted": "Оценка", "graderaw": "Оценка", "grademax": "Макс. балл", "grademin": "Мин. балл",
    "feedback": "Фидбэк", "lettergradeformatted": "Буквенная оценка", "gradeishidden": "Оценка скрыта",
    "locked": "Заблокировано", "itemname": "Название",
    "duedate": "Дедлайн", "allowsubmissionsfromdate": "Приём работ с", "cutoffdate": "Последний срок сдачи",
    "intro": "Описание", "introattachments": "Файлы задания", "name": "Название", "nosubmissions": "Без сдачи",
    "status": "Статус сдачи", "gradingstatus": "Статус оценивания", "extensionduedate": "Продление до",
    "grade": "Оценка", "feedback_comments": "Комментарий преподавателя", "feedback_files": "Файлы фидбэка",
    "attemptnumber": "Попытка", "timeopen": "Открывается", "timeclose": "Закрывается",
    "timelimit": "Лимит времени", "attempts": "Попытки", "maxgrade": "Макс. балл",
    "summary": "Описание секции", "visible": "Видимость", "uservisible": "Доступность",
    "visibleoncoursepage": "На странице курса", "description": "Описание", "dates": "Даты",
    "section_id": "Секция", "externalurl": "Ссылка", "modname": "Тип",
    "filesize": "Размер", "timemodified": "Изменён", "filename": "Имя", "filepath": "Путь", "mimetype": "Тип файла",
    "module": "Модуль", "subject": "Тема", "message": "Текст", "author": "Автор", "pinned": "Закреплено",
    "replies": "Ответов", "fullname": "Название", "shortname": "Код курса", "enddate": "Окончание курса",
    "timesort": "Срок", "type": "Тип", "text": "Текст", "parent": "Ответ на", "percentageformatted": "Процент",
}

TS_FIELDS = {
    "duedate", "allowsubmissionsfromdate", "cutoffdate", "extensionduedate", "timeopen", "timeclose",
    "timemodified", "enddate", "timesort", "created", "timecreated", "startdate",
}
LONG_TEXT_FIELDS = {"feedback", "intro", "summary", "description", "feedback_comments", "message", "text"}
FILE_LIST_FIELDS = {"introattachments", "feedback_files"}
BOOL_FIELDS = {"visible", "uservisible", "visibleoncoursepage", "locked", "gradeishidden", "pinned", "nosubmissions"}
SKIP_FIELDS = {"cmid", "graderaw", "discussion", "forum_type", "forum_name", "itemmodule", "section_name", "mimetype",
               "number", "component", "eventtype", "contexturlname", "modulename"}

STATUS_RU = {
    "new": "не сдано", "draft": "черновик", "submitted": "сдано", "reopened": "переоткрыто",
    "graded": "оценено", "notgraded": "не оценено", "released": "оценка опубликована",
    "inprogress": "в процессе", "finished": "завершена", "overdue": "просрочена", "abandoned": "брошена",
}


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=False)


def esc_attr(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def cut(text: str, limit: int = TEXT_PREVIEW) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def fmt_ts(ts: Any, tz: ZoneInfo) -> str:
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        return str(ts)
    if ts <= 0:
        return "не задан"
    return datetime.fromtimestamp(ts, tz).strftime("%d.%m.%Y %H:%M")


def fmt_size(n: Any) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return str(n)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def fmt_num(v: Any) -> str:
    if v is None or v == "":
        return "—"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return str(int(f)) if f.is_integer() else f"{f:.2f}".rstrip("0").rstrip(".")


def fmt_grade(data: dict) -> str:
    """'85/100' для grade item, '—' если оценки нет."""
    g = data.get("gradeformatted")
    if data.get("graderaw") is None and (g in (None, "", "-")):
        return "—"
    g = g if g not in (None, "", "-") else fmt_num(data.get("graderaw"))
    mx = data.get("grademax")
    if mx is not None and "/" not in str(g) and "%" not in str(g):
        return f"{g}/{fmt_num(mx)}"
    return str(g)


def fmt_value(field: str, v: Any, tz: ZoneInfo) -> str:
    if field in TS_FIELDS:
        return fmt_ts(v, tz)
    if v is None or v == "" or v == []:
        return "—"
    if field == "filesize":
        return fmt_size(v)
    if field in BOOL_FIELDS:
        if field in ("visible", "uservisible", "visibleoncoursepage"):
            return "видно" if v else "скрыто"
        return "да" if v else "нет"
    if field == "timelimit":
        return f"{int(v) // 60} мин" if v else "без лимита"
    if field in ("status", "gradingstatus"):
        return STATUS_RU.get(str(v), str(v))
    if field in FILE_LIST_FIELDS:
        return ", ".join(f.get("filename", "?") for f in v) if isinstance(v, list) else str(v)
    if field == "attempts" and isinstance(v, list):
        return fmt_attempts(v)
    if field == "dates" and isinstance(v, list):
        return "; ".join(f"{d.get('label') or ''} {fmt_ts(d.get('timestamp'), tz)}".strip() for d in v) or "—"
    if isinstance(v, float):
        return fmt_num(v)
    return cut(str(v))


def fmt_attempts(attempts: list) -> str:
    if not attempts:
        return "нет попыток"
    last = max(attempts, key=lambda a: a.get("attempt") or 0)
    st = STATUS_RU.get(str(last.get("state")), str(last.get("state")))
    pts = f", баллы {fmt_num(last.get('sumgrades'))}" if last.get("sumgrades") is not None else ""
    return f"{len(attempts)} шт., последняя №{last.get('attempt')}: {st}{pts}"


def _file_list_diff(old: list, new: list, tz: ZoneInfo) -> list[str]:
    def k(f):
        return f"{f.get('filepath', '/')}{f.get('filename')}"
    o = {k(f): f for f in old or []}
    n = {k(f): f for f in new or []}
    lines = []
    for key in sorted(set(n) - set(o)):
        lines.append(f"  ➕ {esc(n[key].get('filename'))} ({fmt_size(n[key].get('filesize'))})")
    for key in sorted(set(o) - set(n)):
        lines.append(f"  ➖ {esc(o[key].get('filename'))}")
    for key in sorted(set(o) & set(n)):
        if o[key] != n[key]:
            lines.append(
                f"  🔄 {esc(n[key].get('filename'))}: {fmt_size(o[key].get('filesize'))} → "
                f"{fmt_size(n[key].get('filesize'))}, {fmt_ts(n[key].get('timemodified'), tz)}"
            )
    return lines


# ----------------------------------------------------------------- заголовки

def headline(ev: Event) -> str:
    k, t, ch = ev.kind, ev.type, ev.changed_fields()
    d, od = ev.data, ev.old_data
    if t == "removed":
        return {
            "course": "❌ Тебя отписали от курса", "grade": "❌ Элемент оценивания удалён",
            "coursegrade": "❌ Итоговая оценка удалена", "assign": "❌ Задание удалено", "quiz": "❌ Квиз удалён",
            "section": "❌ Секция удалена", "module": "❌ Модуль удалён", "file": "❌ Файл удалён",
            "forum": "❌ Форум удалён", "post": "❌ Пост удалён",
        }.get(k, "❌ Удалено")
    if k == "course":
        return "🆕 Тебя записали на курс" if t == "added" else "✏️ Курс изменён"
    if k in ("grade", "coursegrade"):
        has_grade = d.get("graderaw") is not None or d.get("gradeformatted") not in (None, "", "-")
        had_grade = od.get("graderaw") is not None or od.get("gradeformatted") not in (None, "", "-")
        if t == "added":
            return "📊 Новая оценка" if has_grade else "🆕 Новый элемент оценивания"
        if ch & {"graderaw", "gradeformatted", "lettergradeformatted"}:
            if k == "coursegrade":
                return "📊 Итоговая оценка за курс изменена"
            if has_grade and not had_grade:
                return "📊 Новая оценка"
            return "📊 Оценка изменена" if has_grade else "📊 Оценку убрали"
        if "feedback" in ch:
            return "💬 Новый фидбэк" if not od.get("feedback") else "💬 Фидбэк изменён"
        return "📊 Элемент оценивания изменён"
    if k == "assign":
        if t == "added":
            return "📝 Новое задание"
        if ch & {"duedate", "cutoffdate", "allowsubmissionsfromdate"}:
            return "⏰ Дедлайн задания изменён"
        if ch == {"introattachments"}:
            return "📁 Файлы задания изменены"
        return "📝 Задание изменено"
    if k == "submission":
        if ch & {"feedback_comments", "feedback_files"}:
            return "💬 Фидбэк по заданию"
        if "grade" in ch:
            return "📊 Оценка за задание"
        if "extensionduedate" in ch:
            return "⏰ Продление дедлайна"
        return "📝 Статус сдачи изменён"
    if k == "quiz":
        if t == "added":
            return "🆕 Новый квиз"
        if ch & {"timeopen", "timeclose", "timelimit"}:
            return "⏰ Даты квиза изменены"
        return "📝 Квиз изменён"
    if k == "quizgrade":
        if "grade" in ch:
            return "📊 Оценка за квиз" if od.get("grade") is None else "📊 Оценка за квиз изменена"
        return "📝 Попытки квиза обновлены"
    if k == "section":
        if t == "added":
            return "🆕 Новая секция"
        if ch & {"visible", "uservisible"}:
            return "👁 Секция открыта" if d.get("visible") and d.get("uservisible", True) else "🙈 Секция скрыта"
        if "name" in ch:
            return "✏️ Секция переименована"
        return "✏️ Описание секции изменено"
    if k == "module":
        if t == "added":
            return f"🆕 Новый модуль: {MODNAMES.get(d.get('modname'), d.get('modname') or '?')}"
        if ch & {"visible", "uservisible", "visibleoncoursepage"}:
            shown = d.get("visible") and d.get("uservisible", True)
            return "👁 Модуль открыт" if shown else "🙈 Модуль скрыт"
        if ch == {"name"}:
            return "✏️ Модуль переименован"
        if "section_id" in ch:
            return "↪️ Модуль перемещён"
        if "dates" in ch:
            return "⏰ Даты модуля изменены"
        return "✏️ Модуль изменён"
    if k == "file":
        return "📁 Новый файл" if t == "added" else "📁 Файл обновлён"
    if k == "forum":
        return "🆕 Новый форум" if t == "added" else "✏️ Форум изменён"
    if k == "discussion":
        if t == "added":
            return "📢 Новое объявление" if d.get("forum_type") == "news" else "💬 Новое обсуждение"
        return "💬 Обсуждение обновлено"
    if k == "post":
        return "💬 Новый пост" if t == "added" else "✏️ Пост изменён"
    if k == "notification":
        return "🔔 Уведомление Moodle"
    if k == "calendar":
        return "⏰ Новое событие в календаре" if t == "added" else "⏰ Срок события изменён"
    return "🆕 Добавлено" if t == "added" else "✏️ Изменено"


# --------------------------------------------------------------------- тело

def _added_lines(ev: Event, tz: ZoneInfo) -> list[str]:
    d, k = ev.data, ev.kind
    L: list[str] = []
    if k in ("grade", "coursegrade"):
        L.append(f"Оценка: <b>{esc(fmt_grade(d))}</b>")
        if d.get("feedback"):
            L.append(f"Фидбэк: «{esc(cut(d['feedback']))}»")
    elif k == "assign":
        L.append(f"Дедлайн: <b>{fmt_ts(d.get('duedate'), tz)}</b>")
        if d.get("cutoffdate"):
            L.append(f"Последний срок: {fmt_ts(d.get('cutoffdate'), tz)}")
        if d.get("intro"):
            L.append(f"Описание: «{esc(cut(d['intro']))}»")
        if d.get("introattachments"):
            L.append(f"Файлы: {esc(fmt_value('introattachments', d['introattachments'], tz))}")
    elif k == "quiz":
        L.append(f"Открывается: {fmt_ts(d.get('timeopen'), tz)}")
        L.append(f"Закрывается: <b>{fmt_ts(d.get('timeclose'), tz)}</b>")
        if d.get("timelimit"):
            L.append(f"Лимит: {fmt_value('timelimit', d['timelimit'], tz)}")
    elif k == "module":
        if d.get("section_name"):
            L.append(f"Секция: {esc(d['section_name'])}")
        if d.get("description"):
            L.append(f"Описание: «{esc(cut(d['description']))}»")
        if d.get("dates"):
            L.append(f"Даты: {esc(fmt_value('dates', d['dates'], tz))}")
    elif k == "file":
        if d.get("module"):
            L.append(f"Модуль: {esc(d['module'])}")
        L.append(f"Размер: {fmt_size(d.get('filesize'))}, изменён {fmt_ts(d.get('timemodified'), tz)}")
    elif k in ("discussion", "post"):
        if d.get("author"):
            L.append(f"Автор: {esc(d['author'])}")
        if d.get("message"):
            L.append(f"«{esc(cut(d['message']))}»")
    elif k == "notification":
        if d.get("text") and d.get("text") != d.get("subject"):
            L.append(f"«{esc(cut(d['text']))}»")
    elif k == "section":
        if d.get("summary"):
            L.append(f"Описание: «{esc(cut(d['summary']))}»")
    elif k == "calendar":
        L.append(f"Срок: <b>{fmt_ts(d.get('timesort'), tz)}</b>")
    elif k == "course":
        if d.get("shortname"):
            L.append(f"Код: {esc(d['shortname'])}")
    return L


def _changed_lines(ev: Event, tz: ZoneInfo) -> list[str]:
    L: list[str] = []
    fields = {c.field: c for c in ev.changes}

    # оценка: «Было: 78/100 → Стало: 85/100»
    if ev.kind in ("grade", "coursegrade") and fields.keys() & {"graderaw", "gradeformatted", "grademax"}:
        L.append(f"Было: {esc(fmt_grade(ev.old_data))} → Стало: <b>{esc(fmt_grade(ev.data))}</b>")
        for f in ("graderaw", "gradeformatted", "grademax"):
            fields.pop(f, None)
    if ev.kind == "file" and ev.data.get("module"):
        L.append(f"Модуль: {esc(ev.data['module'])}")
    if ev.kind == "module" and "section_id" in fields:
        L.append(f"Новая секция: {esc(ev.data.get('section_name') or '?')}")
        fields.pop("section_id")

    for f, c in fields.items():
        if f in SKIP_FIELDS:
            continue
        label = FIELD_LABELS.get(f, f)
        if f in FILE_LIST_FIELDS:
            lines = _file_list_diff(c.old or [], c.new or [], tz)
            if lines:
                L.append(f"{label}:")
                L.extend(lines)
        elif f in LONG_TEXT_FIELDS:
            if not c.old:
                L.append(f"{label}: «{esc(cut(c.new or ''))}»")
            elif not c.new:
                L.append(f"{label}: удалён(о)")
            else:
                L.append(f"{label}:\n  было: «{esc(cut(c.old, 150))}»\n  стало: «{esc(cut(c.new))}»")
        else:
            L.append(f"{label}: {esc(fmt_value(f, c.old, tz))} → <b>{esc(fmt_value(f, c.new, tz))}</b>")

    # к оценке полезно сразу приложить фидбэк, даже если он не менялся
    if ev.kind in ("grade", "coursegrade") and "feedback" not in fields and ev.data.get("feedback"):
        L.append(f"Фидбэк: «{esc(cut(ev.data['feedback']))}»")
    return L


def render_event(ev: Event, tz: ZoneInfo, course_name: str | None = None) -> str:
    lines = [f"<b>{esc(headline(ev))}</b>"]
    if course_name:
        lines.append(f"Курс: {esc(course_name)}")
    if ev.kind != "course":
        lines.append(f"Элемент: <b>{esc(ev.title)}</b>")
    else:
        lines.append(f"<b>{esc(ev.title)}</b>")
    if ev.type == "added":
        lines += _added_lines(ev, tz)
    elif ev.type == "changed":
        lines += _changed_lines(ev, tz)
    if ev.url and ev.type != "removed":
        lines.append(f'🔗 <a href="{esc_attr(ev.url)}">Открыть в Moodle</a>')
    block = "\n".join(lines)
    if len(block) > BLOCK_LIMIT:
        # аварийно: режем по строкам, чтобы не разорвать HTML-тег
        kept, size = [], 0
        for line in lines:
            if size + len(line) + 1 > BLOCK_LIMIT - 20:
                break
            kept.append(line)
            size += len(line) + 1
        block = "\n".join(kept) + "\n…"
    return block


# ------------------------------------------------------------ сборка сообщений

def pack(blocks: Iterable[str], header: str = "", limit: int = SAFE_LIMIT) -> list[str]:
    """Склеивает блоки в сообщения не длиннее limit, не разрывая блоки."""
    out: list[str] = []
    cur = header
    for b in blocks:
        sep = "\n\n" if cur else ""
        if len(cur) + len(sep) + len(b) > limit and cur and cur != header:
            out.append(cur)
            cur = (header + "\n\n" if header else "") + b
        else:
            cur = cur + sep + b
    if cur and cur != header:
        out.append(cur)
    return out


def format_events(
    events: list[Event],
    course_names: dict[int, str],
    tz: ZoneInfo,
    group_threshold: int = 3,
) -> list[str]:
    by_course: "OrderedDict[int, list[Event]]" = OrderedDict()
    for ev in events:
        by_course.setdefault(ev.course_id, []).append(ev)

    messages: list[str] = []
    for cid, evs in by_course.items():
        name = course_names.get(cid) or (evs[0].title if evs[0].kind == "course" else None) or (
            "Moodle" if cid == 0 else f"Курс {cid}"
        )
        if len(evs) >= group_threshold:
            header = f"📚 <b>{esc(name)}</b> — изменений: {len(evs)}"
            messages += pack((render_event(ev, tz) for ev in evs), header=header)
        else:
            for ev in evs:
                cname = None if (ev.kind == "course" or cid == 0) else name
                messages.append(render_event(ev, tz, cname))
    return messages


# ----------------------------------------------------------------- /grades, /deadlines

def format_grades(entities: Iterable[Entity], course_names: dict[int, str], muted: set[int]) -> list[str]:
    per_course: dict[int, dict[str, Any]] = {}
    for e in entities:
        if e.kind not in ("grade", "coursegrade"):
            continue
        slot = per_course.setdefault(e.course_id, {"total": None, "items": []})
        if e.kind == "coursegrade":
            slot["total"] = e
        elif fmt_grade(e.data) != "—":
            slot["items"].append(e)
    if not per_course:
        return ["Оценок пока нет (или функция оценок недоступна)."]
    blocks = []
    for cid in sorted(per_course, key=lambda c: course_names.get(c, "")):
        slot = per_course[cid]
        total = fmt_grade(slot["total"].data) if slot["total"] else "—"
        pct = slot["total"].data.get("percentageformatted") if slot["total"] else None
        mute = " 🔇" if cid in muted else ""
        lines = [f"📚 <b>{esc(course_names.get(cid, cid))}</b>{mute}",
                 f"Итог: <b>{esc(total)}</b>" + (f" ({esc(pct)})" if pct and pct != "-" else "")]
        for e in slot["items"]:
            lines.append(f"  • {esc(cut(e.title, 60))}: {esc(fmt_grade(e.data))}")
        blocks.append("\n".join(lines))
    return pack(blocks, header="📊 <b>Текущие оценки</b>")


def format_deadlines(items: list[dict], tz: ZoneInfo, days: int = 7) -> list[str]:
    """items: [{name, course, ts, url, done(bool|None)}]"""
    if not items:
        return [f"⏰ Дедлайнов на ближайшие {days} дн. нет 🎉"]
    blocks = []
    for it in sorted(items, key=lambda x: x["ts"]):
        mark = "✅" if it.get("done") else "⏳"
        line = f"{mark} <b>{fmt_ts(it['ts'], tz)}</b> — {esc(it['name'])}\n    {esc(it.get('course') or '')}"
        if it.get("url"):
            line += f' · <a href="{esc_attr(it["url"])}">открыть</a>'
        blocks.append(line)
    return pack(blocks, header=f"⏰ <b>Дедлайны на {days} дн.</b>")


def format_reminder(item: dict, hours: int, tz: ZoneInfo) -> str:
    return (
        f"<b>⏰ Дедлайн через ~{hours} ч</b>\n"
        f"Курс: {esc(item.get('course') or '')}\n"
        f"Элемент: <b>{esc(item['name'])}</b>\n"
        f"Срок: <b>{fmt_ts(item['ts'], tz)}</b>\n"
        + (f'🔗 <a href="{esc_attr(item["url"])}">Открыть в Moodle</a>' if item.get("url") else "")
    ).strip()
