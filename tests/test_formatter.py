from zoneinfo import ZoneInfo

from differ import diff
from formatter import TG_LIMIT, format_events, render_event, pack
from models import Entity, Event, FieldChange
from snapshot import html_to_text, strip_token
from tests.factories import course, file, grade, module, scopes, snap

TZ = ZoneInfo("Asia/Almaty")
NAMES = {1: "CSCI 341 — Database Systems"}


def events(old, new):
    return diff(snap(*old), snap(*new), scopes(*old, *new), scopes(*old)).events


def test_grade_changed_message():
    evs = events([grade(raw=78, fmt="78.00")], [grade(raw=85, fmt="85.00", feedback="Хорошо, но <см. п.2>")])
    msgs = format_events(evs, NAMES, TZ)
    assert len(msgs) == 1
    m = msgs[0]
    assert "📊 Оценка изменена" in m
    assert "Курс: CSCI 341 — Database Systems" in m
    assert "Элемент: <b>Assignment 3</b>" in m
    assert "Было: 78.00/100 → Стало: <b>85.00/100</b>" in m
    assert "&lt;см. п.2&gt;" in m           # экранирование
    assert 'href="https://m/mod/assign/view.php?id=77"' in m


def test_grade_appeared_message():
    m = format_events(events([grade()], [grade(raw=90, fmt="90.00")]), NAMES, TZ)[0]
    assert "📊 Новая оценка" in m and "Было: —" in m


def test_feedback_only():
    m = format_events(events([grade(raw=90, fmt="90.00")], [grade(raw=90, fmt="90.00", feedback="Nice")]), NAMES, TZ)[0]
    assert "💬 Новый фидбэк" in m and "«Nice»" in m


def test_file_updated_message():
    m = format_events(events([file(size=1000)], [file(size=2 * 1024 * 1024, tm=1_700_000_000)]), NAMES, TZ)[0]
    assert "📁 Файл обновлён" in m
    assert "Размер: 1000 Б → <b>2.0 МБ</b>" in m
    assert "🔗" in m


def test_module_removed_message():
    m = format_events(events([module(cmid=6, name="Lecture 2")], []), NAMES, TZ)
    # пустой новый ответ по области — не удаление; удаление — когда в области остались другие модули
    assert m == []
    m = format_events(events([module(cmid=5), module(cmid=6, name="Lecture 2")], [module(cmid=5)]), NAMES, TZ)[0]
    assert "❌ Модуль удалён" in m and "Lecture 2" in m


def test_noise_produces_no_message():
    assert format_events(events([course(lastaccess=1)], [course(lastaccess=2)]), NAMES, TZ) == []


def test_grouping_by_course():
    old = [module(cmid=i, name=f"M{i}") for i in range(5)]
    new = [module(cmid=i, name=f"M{i} (upd)") for i in range(5)]
    msgs = format_events(events(old, new), NAMES, TZ, group_threshold=3)
    assert len(msgs) == 1
    assert "изменений: 5" in msgs[0]


def test_long_messages_are_split():
    long_text = "x" * 280
    evs = [Event("added", "discussion", f"discussion:{i}", 1, f"Тема {i}", "https://m/d",
                 data={"author": "A", "message": long_text, "forum_type": "news"}) for i in range(60)]
    msgs = format_events(evs, NAMES, TZ, group_threshold=3)
    assert len(msgs) > 1
    assert all(len(m) <= TG_LIMIT for m in msgs)
    assert sum(m.count("📢 Новое объявление") for m in msgs) == 60


def test_single_huge_block_is_truncated():
    ev = Event("changed", "assign", "assign:1", 1, "A", "https://m",
               changes=[FieldChange(f"f{i}", "a" * 200, "b" * 200) for i in range(60)])
    block = render_event(ev, TZ)
    assert len(block) < TG_LIMIT


def test_pack_respects_limit():
    blocks = ["y" * 1500] * 7
    out = pack(blocks, header="H")
    assert all(len(m) <= 4000 for m in out)


def test_strip_token():
    url = "https://m/webservice/pluginfile.php/1/mod_resource/content/2/a.pdf?forcedownload=1&token=abcdef123"
    assert strip_token(url) == "https://m/pluginfile.php/1/mod_resource/content/2/a.pdf?forcedownload=1"
    assert strip_token("https://m/x.pdf?token=abc") == "https://m/x.pdf"


def test_html_to_text():
    assert html_to_text("<p>Hello&nbsp;<b>world</b></p><p>2</p>") == "Hello world\n2"
