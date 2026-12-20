from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

_local = threading.local()
_homes: dict[tuple[str, str, str], Path] = {}


def home(directory: str | os.PathLike[str] | None = None) -> Path:
    env = os.environ.get("NOREDO_DIR", "")
    memo_key = (os.fspath(directory) if directory else "", env, os.getcwd())
    root = _homes.get(memo_key)
    if root is None or not root.exists():
        root = Path(directory or env or ".noredo").resolve()
        if not root.exists():
            root.mkdir(parents=True, exist_ok=True)
            (root / ".gitignore").write_text("*\n", encoding="utf-8")
        _homes[memo_key] = root
    return root


_SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    job      TEXT NOT NULL,
    item     TEXT NOT NULL,
    status   TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    error    TEXT,
    label    TEXT,
    updated  REAL NOT NULL,
    PRIMARY KEY (job, item)
);
CREATE TABLE IF NOT EXISTS cache (
    name     TEXT NOT NULL,
    code     TEXT NOT NULL,
    args     TEXT NOT NULL,
    value    BLOB NOT NULL,
    created  REAL NOT NULL,
    PRIMARY KEY (name, code, args)
);
"""


def connect(directory: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    path = home(directory) / "noredo.sqlite3"
    conns = getattr(_local, "conns", None)
    if conns is None:
        conns = _local.conns = {}
    conn = conns.get(path)
    if conn is None:
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_SCHEMA)
        conns[path] = conn
    return conn


def close_all() -> None:
    for conn in getattr(_local, "conns", {}).values():
        conn.close()
    _local.conns = {}
    _homes.clear()


def done_items(conn: sqlite3.Connection, job: str) -> set[str]:
    return {row[0] for row in conn.execute("SELECT item FROM items WHERE job=? AND status='done'", (job,))}


def mark(conn: sqlite3.Connection, job: str, item: str, status: str, error: str | None, label: str | None) -> None:
    conn.execute(
        """INSERT INTO items (job, item, status, attempts, error, label, updated) VALUES (?, ?, ?, 1, ?, ?, ?)
           ON CONFLICT(job, item) DO UPDATE SET status=excluded.status, attempts=attempts+1,
               error=excluded.error, label=excluded.label, updated=excluded.updated""",
        (job, item, status, error, label, time.time()),
    )


def jobs(conn: sqlite3.Connection) -> list[tuple[str, int, int, float]]:
    return list(
        conn.execute(
            """SELECT job, SUM(status='done'), SUM(status='failed'), MAX(updated)
               FROM items GROUP BY job ORDER BY MAX(updated) DESC"""
        )
    )


def failures(conn: sqlite3.Connection, job: str) -> list[tuple[str, int, str]]:
    return list(
        conn.execute(
            "SELECT COALESCE(label, item), attempts, error FROM items WHERE job=? AND status='failed' ORDER BY updated",
            (job,),
        )
    )


def reset(conn: sqlite3.Connection, job: str | None) -> int:
    if job is None:
        return conn.execute("DELETE FROM items").rowcount
    return conn.execute("DELETE FROM items WHERE job=?", (job,)).rowcount


def cache_get(conn: sqlite3.Connection, name: str, code: str, args: str) -> bytes | None:
    row = conn.execute("SELECT value FROM cache WHERE name=? AND code=? AND args=?", (name, code, args)).fetchone()
    return row[0] if row else None


def cache_put(conn: sqlite3.Connection, name: str, code: str, args: str, value: bytes) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO cache (name, code, args, value, created) VALUES (?, ?, ?, ?, ?)",
        (name, code, args, value, time.time()),
    )


def cache_clear(conn: sqlite3.Connection, name: str | None = None, *, keep_code: str | None = None) -> int:
    if name is None:
        n = conn.execute("DELETE FROM cache").rowcount
    elif keep_code is None:
        n = conn.execute("DELETE FROM cache WHERE name=?", (name,)).rowcount
    else:
        n = conn.execute("DELETE FROM cache WHERE name=? AND code<>?", (name, keep_code)).rowcount
    return n


def cache_summary(conn: sqlite3.Connection) -> list[tuple[str, int, int, int]]:
    return list(
        conn.execute(
            """SELECT name, COUNT(*), SUM(LENGTH(value)), COUNT(DISTINCT code)
               FROM cache GROUP BY name ORDER BY name"""
        )
    )


def vacuum(conn: sqlite3.Connection) -> None:
    conn.execute("VACUUM")
