from differ import diff
from models import Entity
from tests.factories import course, file, grade, module, scopes, snap


def run(old, new, ok=None, known=None, **kw):
    return diff(snap(*old), snap(*new), ok if ok is not None else scopes(*old, *new),
                known if known is not None else scopes(*old), **kw)


def test_grade_appeared():
    r = run([course(), grade(raw=None, fmt="-")], [course(), grade(raw=85, fmt="85.00")])
    assert len(r.events) == 1
    ev = r.events[0]
    assert ev.type == "changed" and ev.kind == "grade"
    assert ev.change("graderaw").old is None and ev.change("graderaw").new == 85


def test_grade_changed():
    r = run([grade(raw=78, fmt="78.00")], [grade(raw=85, fmt="85.00", feedback="Good job")])
    ev = r.events[0]
    assert {"graderaw", "gradeformatted", "feedback"} <= ev.changed_fields()
    assert ev.change("graderaw").old == 78 and ev.change("graderaw").new == 85


def test_new_grade_item_added():
    r = run([course(), grade(gid=10)], [course(), grade(gid=10), grade(gid=11, raw=50, fmt="50.00")])
    assert [(e.type, e.key) for e in r.events] == [("added", "grade:11")]


def test_file_updated():
    r = run([module(), file(size=1000, tm=111)], [module(), file(size=2048, tm=222)])
    assert len(r.events) == 1
    ev = r.events[0]
    assert ev.kind == "file" and ev.type == "changed"
    assert ev.changed_fields() == {"filesize", "timemodified"}


def test_module_removed():
    r = run([module(cmid=5), module(cmid=6, name="Lecture 2")], [module(cmid=5)])
    assert [(e.type, e.key) for e in r.events] == [("removed", "module:6")]
    assert "module:6" not in r.merged


def test_noise_field_ignored():
    r = run([course(lastaccess=1000), grade(raw=78, fmt="78.00")],
            [course(lastaccess=999999), grade(raw=78, fmt="78.00", weightformatted="12 %", gradedategraded=5)])
    assert r.events == []
    # но в снапшот новые значения всё равно попадают
    assert r.merged["course:1"].data["lastaccess"] == 999999


def test_array_order_ignored():
    files_a = [{"filename": "a.pdf", "filesize": 1}, {"filename": "b.pdf", "filesize": 2}]
    a = Entity("assign:1", "assign", "assign:1", 1, "A", "u", {"name": "A", "introattachments": files_a})
    b = Entity("assign:1", "assign", "assign:1", 1, "A", "u", {"name": "A", "introattachments": files_a[::-1]})
    assert run([a], [b]).events == []


def test_failed_scope_is_not_deletion():
    old = [course(), module(cmid=5), file()]
    # контент курса не собрался (ошибка API) → области нет в ok_scopes
    r = run(old, [course()], ok={"courses"})
    assert r.events == []
    assert "module:5" in r.merged and "file:5:/lecture1.pdf" in r.merged


def test_empty_response_is_not_deletion():
    old = [course(), module(cmid=5)]
    r = run(old, [course()], ok={"courses", "contents:1"})
    assert r.events == []
    assert "contents:1" in r.skipped_scopes
    assert "module:5" in r.merged


def test_first_run_is_baseline():
    r = run([], [course(), module(), file(), grade(raw=90, fmt="90")], known=set())
    assert r.events == []
    assert len(r.merged) == 4
    assert r.new_scopes == {"courses", "contents:1", "grades:1"}


def test_new_course_content_is_baseline():
    old = [course(1)]
    new = [course(1), course(2, "MATH 161"), module(cmid=9, cid=2)]
    r = run(old, new)
    assert [(e.type, e.key) for e in r.events] == [("added", "course:2")]


def test_unenrolled_course_cleans_up_silently():
    old = [course(1), course(2, "MATH 161"), module(cmid=9, cid=2)]
    r = run(old, [course(1)], ok={"courses"})
    assert [(e.type, e.key) for e in r.events] == [("removed", "course:2")]
    assert "module:9" not in r.merged


def test_sticky_kind_not_removed():
    n = Entity("notification:1", "notification", "notifications", 0, "Hi", "u", {"subject": "Hi", "read": False})
    n2 = Entity("notification:2", "notification", "notifications", 0, "Yo", "u", {"subject": "Yo", "read": False})
    r = run([n], [n2])
    assert [(e.type, e.key) for e in r.events] == [("added", "notification:2")]
    assert "notification:1" in r.merged


def test_notification_read_flag_is_noise():
    a = Entity("notification:1", "notification", "notifications", 0, "Hi", "u", {"subject": "Hi", "read": False})
    b = Entity("notification:1", "notification", "notifications", 0, "Hi", "u", {"subject": "Hi", "read": True})
    assert run([a], [b]).events == []


def test_posts_baseline_cutoff():
    p_old = Entity("post:1", "post", "posts:7", 1, "Q", "u", {"created": 100, "message": "old"})
    p_new = Entity("post:2", "post", "posts:7", 1, "Re: Q", "u", {"created": 500, "message": "new"})
    r = diff({}, snap(p_old, p_new), {"posts:7"}, set(), baseline_cutoffs={"posts:7": 300})
    assert [e.key for e in r.events] == ["post:2"]


def test_quiz_grade_deduplicated_with_gradebook():
    g_old, g_new = grade(raw=None, cmid=55), grade(raw=8, fmt="8.00", cmid=55)
    q_old = Entity("quizgrade:3", "quizgrade", "quizattempts:3", 1, "Quiz", "u", {"grade": None, "cmid": 55, "attempts": []})
    q_new = Entity("quizgrade:3", "quizgrade", "quizattempts:3", 1, "Quiz", "u", {"grade": 8, "cmid": 55, "attempts": []})
    r = run([g_old, q_old], [g_new, q_new])
    assert [e.kind for e in r.events] == ["grade"]
