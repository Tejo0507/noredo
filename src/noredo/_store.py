from __future__ import annotations

import os
import sqlite3
import sys
import threading
import time
import warnings
from pathlib import Path

_local = threading.local()
_homes: dict[tuple[str, str, str, str], Path] = {}

PROJECT_MARKERS = (".git", ".hg", "pyproject.toml", "setup.cfg", "setup.py")


def _main_file() -> str:
    main = sys.modules.get("__main__")
    file = getattr(main, "__file__", None)
    if not file:
        return ""
    from ._fingerprint import is_user_file

    return os.path.abspath(file) if is_user_file(file) else ""


def project_root(start: Path) -> Path:
    for folder in (start, *start.parents):
        if any((folder / marker).exists() for marker in PROJECT_MARKERS):
            return folder
    return start


def _default_home() -> Path:
    main = _main_file()
    start = Path(main).parent if main else Path.cwd()
    return project_root(start.resolve()) / ".noredo"


def home(directory: str | os.PathLike[str] | None = None) -> Path:
    env = os.environ.get("NOREDO_DIR", "")
    memo_key = (os.fspath(directory) if directory else "", env, os.getcwd(), _main_file())
    root = _homes.get(memo_key)
    if root is None or not root.exists():
        root = Path(directory).resolve() if directory else Path(env).resolve() if env else _default_home()
        if not root.exists():
            root.mkdir(parents=True, exist_ok=True)
            (root / ".gitignore").write_text("*\n", encoding="utf-8")
        _homes[memo_key] = root
    return root


SCHEMA_VERSION = 2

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
    sig      BLOB,
    PRIMARY KEY (name, code, args)
);
"""


def connect(directory: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    path = home(directory) / "noredo.sqlite3"
    pid = os.getpid()
    if getattr(_local, "pid", None) != pid:
        _local.pid = pid
        _local.conns = {}
    conns: dict[Path, sqlite3.Connection] = _local.conns
    conn = conns.get(path)
    if conn is None:
        conn = _open(path)
        conns[path] = conn
    return conn


_warned: set[str] = set()


def warn_once(topic: str, message: str) -> None:
    if topic in _warned:
        return
    _warned.add(topic)
    warnings.warn(f"noredo: {message}", RuntimeWarning, stacklevel=3)


def _open(path: Path) -> sqlite3.Connection:
    try:
        return _open_once(path)
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError):
            raise
        stamp = time.strftime("%Y%m%d-%H%M%S")
        moved = path.with_name(f"{path.name}.corrupt-{stamp}")
        for suffix in ("", "-wal", "-shm"):
            part = Path(f"{path}{suffix}")
            if part.exists():
                os.replace(part, Path(f"{moved}{suffix}"))
        warn_once(
            f"corrupt:{path}",
            f"{path} couldn't be read ({exc}). It was moved to {moved.name} and a fresh one was started.",
        )
        return _open_once(path)


def _open_once(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=60, isolation_level=None, check_same_thread=False)
    try:
        return _prepare(conn, path)
    except BaseException:
        conn.close()
        raise


def _prepare(conn: sqlite3.Connection, path: Path) -> sqlite3.Connection:
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"{path} was written by a newer version of noredo (schema {version}). Upgrade noredo to use it."
        )
    conn.executescript(_SCHEMA)
    if version < SCHEMA_VERSION:
        _migrate(conn, version)
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
    return conn


def _migrate(conn: sqlite3.Connection, version: int) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(cache)")}
    if "sig" not in columns:
        conn.execute("ALTER TABLE cache ADD COLUMN sig BLOB")


def close_all() -> None:
    if getattr(_local, "pid", None) == os.getpid():
        for conn in _local.conns.values():
            conn.close()
    _local.pid = None
    _local.conns = {}
    _homes.clear()
    _warned.clear()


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


def cache_get(conn: sqlite3.Connection, name: str, code: str, args: str) -> tuple[bytes, bytes | None, float] | None:
    row = conn.execute(
        "SELECT value, sig, created FROM cache WHERE name=? AND code=? AND args=?", (name, code, args)
    ).fetchone()
    return (row[0], row[1], row[2]) if row else None


def cache_put(
    conn: sqlite3.Connection, name: str, code: str, args: str, value: bytes, sig: bytes | None = None
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO cache (name, code, args, value, created, sig) VALUES (?, ?, ?, ?, ?, ?)",
        (name, code, args, value, time.time(), sig),
    )


def cache_clear(conn: sqlite3.Connection, name: str | None = None, *, keep_code: str | None = None) -> int:
    if name is None:
        n = conn.execute("DELETE FROM cache").rowcount
    elif keep_code is None:
        n = conn.execute("DELETE FROM cache WHERE name=?", (name,)).rowcount
    else:
        n = conn.execute("DELETE FROM cache WHERE name=? AND code<>?", (name, keep_code)).rowcount
    return n


def cache_prune(conn: sqlite3.Connection, *, older_than: float | None = None, old_code: bool = True) -> int:
    removed = 0
    if old_code:
        removed += conn.execute(
            """DELETE FROM cache WHERE (name, code) NOT IN (
                   SELECT name, code FROM (
                       SELECT name, code, ROW_NUMBER() OVER (PARTITION BY name ORDER BY MAX(created) DESC) AS rank
                       FROM cache GROUP BY name, code
                   ) WHERE rank = 1
               )"""
        ).rowcount
    if older_than is not None:
        removed += conn.execute("DELETE FROM cache WHERE created < ?", (time.time() - older_than,)).rowcount
    return removed


def cache_summary(conn: sqlite3.Connection) -> list[tuple[str, int, int, int]]:
    return list(
        conn.execute(
            """SELECT name, COUNT(*), SUM(LENGTH(value)), COUNT(DISTINCT code)
               FROM cache GROUP BY name ORDER BY name"""
        )
    )


def vacuum(conn: sqlite3.Connection) -> None:
    conn.execute("VACUUM")
