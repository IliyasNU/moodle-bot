"""SQLite-хранилище: снапшот сущностей, известные области, настройки, mute, напоминания."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from models import Entity

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    key        TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    scope      TEXT NOT NULL,
    course_id  INTEGER NOT NULL,
    title      TEXT,
    url        TEXT,
    data       TEXT NOT NULL,
    hash       TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entities_scope ON entities(scope);
CREATE INDEX IF NOT EXISTS idx_entities_course ON entities(course_id);
CREATE TABLE IF NOT EXISTS scopes (
    scope      TEXT PRIMARY KEY,
    first_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS muted (
    course_id INTEGER PRIMARY KEY,
    name      TEXT
);
CREATE TABLE IF NOT EXISTS reminders (
    key     TEXT PRIMARY KEY,
    sent_at INTEGER NOT NULL
);
"""


class Storage:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # --------------------------------------------------------------- entities

    def load_entities(self) -> dict[str, Entity]:
        out = {}
        for key, kind, scope, cid, title, url, data in self.db.execute(
            "SELECT key, kind, scope, course_id, title, url, data FROM entities"
        ):
            out[key] = Entity(key=key, kind=kind, scope=scope, course_id=cid, title=title or "",
                              url=url or "", data=json.loads(data))
        return out

    def known_scopes(self) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT scope FROM scopes")}

    def save_snapshot(self, entities: dict[str, Entity], new_scopes: set[str]) -> None:
        now = int(time.time())
        with self.db:
            self.db.execute("DELETE FROM entities")
            self.db.executemany(
                "INSERT INTO entities(key, kind, scope, course_id, title, url, data, hash, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                [
                    (e.key, e.kind, e.scope, e.course_id, e.title, e.url,
                     json.dumps(e.data, ensure_ascii=False, sort_keys=True), e.hash, now)
                    for e in entities.values()
                ],
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO scopes(scope, first_seen) VALUES (?, ?)",
                [(s, now) for s in new_scopes],
            )
            # области, от которых не осталось ни одной сущности и которые больше не встречаются, не чистим:
            # повторное появление пустой области не должно превращаться в baseline с потерей событий

    def count_entities(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM entities").fetchone()[0]

    # ------------------------------------------------------------------- meta

    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return row[0]

    def set(self, key: str, value: Any) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    # ------------------------------------------------------------------- mute

    def muted(self) -> dict[int, str]:
        return {cid: name for cid, name in self.db.execute("SELECT course_id, name FROM muted")}

    def mute(self, course_id: int, name: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO muted(course_id, name) VALUES (?, ?)", (course_id, name))

    def unmute(self, course_id: int | None = None) -> None:
        with self.db:
            if course_id is None:
                self.db.execute("DELETE FROM muted")
            else:
                self.db.execute("DELETE FROM muted WHERE course_id=?", (course_id,))

    # -------------------------------------------------------------- reminders

    def reminder_sent(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM reminders WHERE key=?", (key,)).fetchone() is not None

    def mark_reminder(self, key: str) -> None:
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO reminders(key, sent_at) VALUES (?, ?)", (key, int(time.time())))
            # старше 60 дней — чистим
            self.db.execute("DELETE FROM reminders WHERE sent_at < ?", (int(time.time()) - 60 * 86400,))
