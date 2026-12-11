"""Общие структуры данных: сущность снапшота и событие изменения."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any


def canonical(value: Any) -> Any:
    """Приводит значение к каноническому виду: ключи отсортированы, порядок в списках не важен."""
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple, set)):
        items = [canonical(v) for v in value]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False, default=str))
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def dumps(value: Any) -> str:
    return json.dumps(canonical(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def data_hash(data: dict) -> str:
    return hashlib.sha256(dumps(data).encode("utf-8")).hexdigest()


@dataclass
class Entity:
    """Одна отслеживаемая сущность (курс, секция, модуль, файл, оценка, пост...)."""

    key: str            # стабильный id, например "module:1234"
    kind: str           # course / section / module / file / grade / coursegrade / assign / submission /
                        # quiz / quizgrade / forum / discussion / post / notification / calendar
    scope: str          # область сбора, например "contents:42"; удаление считается только внутри
                        # успешно собранной области
    course_id: int
    title: str
    url: str
    data: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.data = canonical(self.data)

    @property
    def hash(self) -> str:
        return data_hash(self.data)


@dataclass
class FieldChange:
    field: str
    old: Any
    new: Any


@dataclass
class Event:
    type: str           # added / removed / changed
    kind: str
    key: str
    course_id: int
    title: str
    url: str
    changes: list[FieldChange] = field(default_factory=list)
    data: dict = field(default_factory=dict)        # актуальные данные (для removed — последние известные)
    old_data: dict = field(default_factory=dict)

    def changed_fields(self) -> set[str]:
        return {c.field for c in self.changes}

    def change(self, name: str) -> FieldChange | None:
        return next((c for c in self.changes if c.field == name), None)
