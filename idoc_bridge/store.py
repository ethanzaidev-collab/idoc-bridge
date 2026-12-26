"""The database: messages, their trace, deliveries, value mappings, tokens and the audit trail. SQLite.

Every change goes through `write`, one transaction with a name. That is where the crash points sit, so no transaction
can be added that the crash test does not know about.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .faults import point

SCHEMA = """
CREATE TABLE IF NOT EXISTS transmissions (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, sender TEXT NOT NULL, format TEXT NOT NULL, raw BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('order', 'confirmation', 'movement', 'status')),
  source_key TEXT NOT NULL UNIQUE,   -- who sent it and under which number; a repeat has the same one
  digest TEXT NOT NULL,              -- of the content, to tell a repeat from a second message under one number
  lane TEXT NOT NULL,                -- messages in one lane are never worked on at the same time
  order_key TEXT NOT NULL DEFAULT '',
  delivery TEXT NOT NULL DEFAULT '', -- sender and delivery number, the reference the warehouse knows it by
  number TEXT NOT NULL DEFAULT '',   -- IDoc number
  transmission INTEGER REFERENCES transmissions (id),
  content TEXT NOT NULL,             -- what was read from it, as JSON
  request TEXT NOT NULL DEFAULT '',  -- what is sent on, fixed before the first attempt
  basis TEXT NOT NULL DEFAULT '{}',  -- how the quantities in the request were worked out, for the way back
  revision INTEGER NOT NULL DEFAULT 0,
  rebuild INTEGER NOT NULL DEFAULT 1,
  state TEXT NOT NULL CHECK (state IN ('ready', 'working', 'done', 'parked', 'dead', 'superseded', 'closed')),
  reason TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0,
  unknown INTEGER NOT NULL DEFAULT 0, -- 1 if a request went out and it is not known what became of it
  answer TEXT NOT NULL DEFAULT '',
  due_at REAL NOT NULL,
  lease TEXT NOT NULL DEFAULT '',
  lease_until REAL NOT NULL DEFAULT 0,
  changes INTEGER NOT NULL DEFAULT 0, -- counts every change of this row
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_by_state ON messages (state, due_at);
CREATE INDEX IF NOT EXISTS messages_by_lane ON messages (lane, state);
CREATE INDEX IF NOT EXISTS messages_by_delivery ON messages (delivery, kind, revision);
CREATE TABLE IF NOT EXISTS trace (
  id INTEGER PRIMARY KEY, message INTEGER NOT NULL REFERENCES messages (id), at REAL NOT NULL,
  actor TEXT NOT NULL, status TEXT NOT NULL DEFAULT '', text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trace_by_message ON trace (message, id);
CREATE TABLE IF NOT EXISTS deliveries (
  ref TEXT PRIMARY KEY, sender TEXT NOT NULL, delivery TEXT NOT NULL,
  newest_key TEXT NOT NULL DEFAULT '', revision INTEGER NOT NULL DEFAULT 0, confirmation INTEGER
);
CREATE TABLE IF NOT EXISTS refused (
  id INTEGER PRIMARY KEY, digest TEXT NOT NULL UNIQUE, at REAL NOT NULL, last_at REAL NOT NULL, seen INTEGER NOT NULL,
  sender TEXT NOT NULL, problems TEXT NOT NULL, raw BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS mappings (
  kind TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL, version INTEGER NOT NULL,
  PRIMARY KEY (kind, source)
);
CREATE TABLE IF NOT EXISTS tokens (
  hash TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, role TEXT NOT NULL, partner TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, revoked_at REAL
);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, who TEXT NOT NULL, action TEXT NOT NULL, object TEXT NOT NULL,
  before TEXT NOT NULL DEFAULT '', after TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS audit_is_final BEFORE UPDATE ON audit
  BEGIN SELECT RAISE (ABORT, 'the audit trail cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS audit_is_kept BEFORE DELETE ON audit
  BEGIN SELECT RAISE (ABORT, 'the audit trail cannot be deleted'); END;
"""

ACTIVE = ("ready", "working")
OPEN = ("ready", "working", "parked", "dead")

Row = dict[str, Any]


class Reader:
    """Queries. Rows come back as plain dictionaries."""

    def __init__(self, connection: sqlite3.Connection, now: Callable[[], float]):
        self._connection = connection
        self.now = now

    def rows(self, query: str, *values: object) -> list[Row]:
        cursor = self._connection.execute(query, values)
        names = [column[0] for column in cursor.description or ()]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def row(self, query: str, *values: object) -> Row | None:
        found = self.rows(query, *values)
        return found[0] if found else None

    def message(self, number: int) -> Row | None:
        return self.row("SELECT * FROM messages WHERE id = ?", number)


class Transaction(Reader):
    """Changes. Only `Store.write` hands these out."""

    def run(self, query: str, *values: object) -> sqlite3.Cursor:
        return self._connection.execute(query, values)

    def insert(self, table: str, /, **values: object) -> int:
        names = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        cursor = self.run(f"INSERT INTO {table} ({names}) VALUES ({marks})", *values.values())
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def update_message(self, message: int, /, **values: object) -> None:
        sets = ", ".join(f"{name} = ?" for name in values)
        self.run(
            f"UPDATE messages SET {sets}, changes = changes + 1, updated_at = ? WHERE id = ?",
            *values.values(),
            self.now(),
            message,
        )

    def trace(self, message: int, actor: str, text: str, status: str = "") -> None:
        self.insert("trace", message=message, at=self.now(), actor=actor, status=status, text=text)

    def audit(self, who: str, action: str, target: str, before: object, after: object, reason: str) -> None:
        self.insert(
            "audit",
            at=self.now(),
            who=who,
            action=action,
            object=target,
            before=as_json(before),
            after=as_json(after),
            reason=reason,
        )

    def next_number(self, name: str) -> int:
        self.run("INSERT INTO counters VALUES (?, 1) ON CONFLICT (name) DO UPDATE SET value = value + 1", name)
        row = self.row("SELECT value FROM counters WHERE name = ?", name)
        assert row is not None
        return int(row["value"])


def as_json(value: object) -> str:
    return "" if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


class Store:
    def __init__(self, path: str, now: Callable[[], float]):
        self.path = path
        self.now = now
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        connection = self._connection()
        connection.executescript(SCHEMA)

    def _connection(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")  # a commit is on the disk before anybody is answered
            connection.execute("PRAGMA foreign_keys = ON")
            self._local.connection = connection
            with self._lock:
                self._all.append(connection)
        return connection

    @contextmanager
    def read(self) -> Iterator[Reader]:
        """Several queries that see one state of the database."""
        connection = self._connection()
        connection.execute("BEGIN")
        try:
            yield Reader(connection, self.now)
        finally:
            connection.execute("ROLLBACK")

    @contextmanager
    def write(self, name: str) -> Iterator[Transaction]:
        connection = self._connection()
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield Transaction(connection, self.now)
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        point(f"{name}, before the commit")
        connection.execute("COMMIT")
        point(f"{name}, after the commit")

    def close(self) -> None:
        with self._lock:
            for connection in self._all:
                connection.close()
            self._all.clear()
        self._local = threading.local()
