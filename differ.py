"""Сравнение старого и нового снапшотов → события added / removed / changed."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from config import STICKY_KINDS, ignored_fields
from models import Entity, Event, FieldChange

KIND_ORDER = [
    "course", "coursegrade", "grade", "submission", "assign", "quizgrade", "quiz",
    "section", "module", "file", "forum", "discussion", "post", "calendar", "notification",
]


@dataclass
class DiffResult:
    events: list[Event] = field(default_factory=list)
    merged: dict[str, Entity] = field(default_factory=dict)   # что сохранить как новый снапшот
    new_scopes: set[str] = field(default_factory=set)         # впервые увиденные области (baseline)
    skipped_scopes: set[str] = field(default_factory=set)     # ошибка/пустой ответ — пропущены


def compare(old: Entity, new: Entity) -> list[FieldChange]:
    if old.hash == new.hash:
        return []
    ignore = ignored_fields(new.kind)
    changes = []
    for f in sorted(set(old.data) | set(new.data)):
        if f in ignore:
            continue
        a, b = old.data.get(f), new.data.get(f)
        if a != b:
            changes.append(FieldChange(f, a, b))
    return changes


def _event(type_: str, ent: Entity, changes=None, old: Entity | None = None) -> Event:
    return Event(
        type=type_, kind=ent.kind, key=ent.key, course_id=ent.course_id, title=ent.title, url=ent.url,
        changes=changes or [], data=ent.data, old_data=old.data if old else {},
    )


def diff(
    old: dict[str, Entity],
    new: dict[str, Entity],
    ok_scopes: set[str],
    known_scopes: set[str],
    baseline_cutoffs: dict[str, int] | None = None,
) -> DiffResult:
    """
    old/new — снапшоты {key: Entity}. ok_scopes — области, которые в этом цикле собраны успешно.
    known_scopes — области, которые уже были в базе (новая область = baseline без уведомлений).
    """
    baseline_cutoffs = baseline_cutoffs or {}
    res = DiffResult()

    old_by_scope: dict[str, list[Entity]] = defaultdict(list)
    new_by_scope: dict[str, list[Entity]] = defaultdict(list)
    for e in old.values():
        old_by_scope[e.scope].append(e)
    for e in new.values():
        new_by_scope[e.scope].append(e)

    effective_ok = set()
    for scope in ok_scopes:
        if not new_by_scope.get(scope) and old_by_scope.get(scope):
            # API вернул пусто, а раньше было что-то — не верим, что всё удалили
            res.skipped_scopes.add(scope)
        else:
            effective_ok.add(scope)

    # 1) всё из необработанных областей переносим как есть
    for key, e in old.items():
        if e.scope not in effective_ok:
            res.merged[key] = e

    # 2) обработанные области
    for scope in effective_ok:
        new_in = new_by_scope.get(scope, [])
        if scope not in known_scopes:
            res.new_scopes.add(scope)
            cutoff = baseline_cutoffs.get(scope)
            for e in new_in:
                res.merged[e.key] = e
                created = e.data.get("created") or e.data.get("timecreated")
                if cutoff is not None and created and int(created) > cutoff and e.key not in old:
                    res.events.append(_event("added", e))
            continue

        for e in new_in:
            res.merged[e.key] = e
            prev = old.get(e.key)
            if prev is None:
                res.events.append(_event("added", e))
            else:
                changes = compare(prev, e)
                if changes:
                    res.events.append(_event("changed", e, changes, prev))

        for e in old_by_scope.get(scope, []):
            if e.key in new:
                continue
            if e.kind in STICKY_KINDS:
                res.merged[e.key] = e      # «выпало из окна» ≠ удалено
            else:
                res.events.append(_event("removed", e))

    # 3) отписали от курса: одно событие про курс, всё остальное по курсу молча чистим
    gone = {ev.course_id for ev in res.events if ev.kind == "course" and ev.type == "removed"}
    if gone:
        res.events = [ev for ev in res.events if ev.course_id not in gone or ev.kind == "course"]
        res.merged = {k: e for k, e in res.merged.items() if e.course_id not in gone}

    res.events = dedupe(res.events)
    order = {k: i for i, k in enumerate(KIND_ORDER)}
    res.events.sort(key=lambda ev: (ev.course_id, order.get(ev.kind, 99), ev.title))
    return res


def dedupe(events: list[Event]) -> list[Event]:
    """
    Одна и та же оценка приходит и из журнала оценок, и из квиза/задания.
    Если в этом цикле есть событие по grade item того же модуля — убираем дубль поля grade.
    """
    graded_cmids = {
        ev.data.get("cmid") for ev in events
        if ev.kind == "grade" and ev.data.get("cmid")
        and (ev.type == "added" or ev.change("graderaw") or ev.change("gradeformatted"))
    }
    out = []
    for ev in events:
        if ev.kind in ("quizgrade", "submission") and ev.type == "changed" and ev.data.get("cmid") in graded_cmids:
            ev.changes = [c for c in ev.changes if c.field != "grade"]
            if not ev.changes:
                continue
        out.append(ev)
    return out
