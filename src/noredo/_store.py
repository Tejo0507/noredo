from __future__ import annotations

import atexit
import contextlib
import os
import sqlite3
import sys
import threading
import time
import warnings
from collections.abc import Callable, Generator
from pathlib import Path
from typing import TypeVar

R = TypeVar("R")

PROJECT_MARKERS = (".git", ".hg", "pyproject.toml", "setup.cfg", "setup.py")
FILE_NAME = "noredo.sqlite3"
SCHEMA_VERSION = 5
BUSY_SECONDS = 60.0
KEPT_VERSIONS = 5

_TABLES = (
    """CREATE TABLE IF NOT EXISTS items (
        job      TEXT NOT NULL,
        item     TEXT NOT NULL,
        status   TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        error    TEXT,
        label    TEXT,
        updated  REAL NOT NULL,
        PRIMARY KEY (job, item)
    )""",
    """CREATE TABLE IF NOT EXISTS cache (
        name     TEXT NOT NULL,
        code     TEXT NOT NULL,
        args     TEXT NOT NULL,
        value    BLOB NOT NULL,
        created  REAL NOT NULL,
        sig      BLOB,
        PRIMARY KEY (name, code, args)
    )""",
    """CREATE TABLE IF NOT EXISTS results (
        job      TEXT NOT NULL,
        item     TEXT NOT NULL,
        value    BLOB NOT NULL,
        sig      BLOB NOT NULL,
        PRIMARY KEY (job, item)
    )""",
    """CREATE TABLE IF NOT EXISTS versions (
        name     TEXT NOT NULL,
        code     TEXT NOT NULL,
        seen     REAL NOT NULL,
        parts    TEXT NOT NULL,
        PRIMARY KEY (name, code)
    )""",
    "CREATE TABLE IF NOT EXISTS legacy_jobs (job TEXT NOT NULL PRIMARY KEY)",
)


class NewerState(RuntimeError):
    pass


_local = threading.local()
_inherited: list[dict[Path, sqlite3.Connection]] = []
_warned: set[str] = set()


def _main_file() -> str:
    main = sys.modules.get("__main__")
    file = getattr(main, "__file__", None)
    if not file:
        return ""
    from ._origin import is_user_file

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
    chosen = os.fspath(directory) if directory else os.environ.get("NOREDO_DIR", "")
    return Path(chosen).resolve() if chosen else _default_home()


class Location:
    def __init__(self, directory: str | os.PathLike[str] | None) -> None:
        self._fixed = home(directory) if directory else None
        self._env = ""
        self._found: Path | None = None

    def path(self) -> Path:
        if self._fixed is not None:
            return self._fixed
        env = os.environ.get("NOREDO_DIR", "")
        if self._found is None or env != self._env:
            self._found = home()
            self._env = env
        return self._found


class _Connections:
    def __init__(self) -> None:
        self.pid = os.getpid()
        self.open: dict[Path, sqlite3.Connection] = {}

    def close(self) -> None:
        if self.pid != os.getpid():
            _inherited.append(self.open)
        else:
            for conn in self.open.values():
                conn.close()
        self.open = {}

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.close()


def exists(root: Path) -> bool:
    return (root / FILE_NAME).exists()


def connect(directory: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    return connect_at(home(directory))


def connect_at(root: Path) -> sqlite3.Connection:
    held: _Connections | None = getattr(_local, "held", None)
    if held is None or held.pid != os.getpid():
        held = _local.held = _Connections()
    conn = held.open.get(root)
    if conn is None:
        _create_folder(root)
        conn = held.open[root] = _open(root / FILE_NAME)
    return conn


def disconnect(root: Path) -> None:
    held: _Connections | None = getattr(_local, "held", None)
    if held is not None and held.pid == os.getpid():
        conn = held.open.pop(root, None)
        if conn is not None:
            conn.close()


def _create_folder(root: Path) -> None:
    if root.exists():
        return
    root.mkdir(parents=True, exist_ok=True)
    (root / ".gitignore").write_text("*\n", encoding="utf-8")


def query(root: Path, ask: Callable[[sqlite3.Connection], R]) -> R:
    try:
        return ask(connect_at(root))
    except sqlite3.DatabaseError as exc:
        if not _is_damage(exc):
            raise
        disconnect(root)
        _replace_damaged(root / FILE_NAME, exc).close()
        return ask(connect_at(root))


def warn_once(topic: str, message: str) -> None:
    if topic in _warned:
        return
    _warned.add(topic)
    warnings.warn(f"noredo: {message}", RuntimeWarning, stacklevel=3)


def _is_damage(exc: BaseException) -> bool:
    return type(exc) is sqlite3.DatabaseError


def _is_busy(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc)


def _open(path: Path) -> sqlite3.Connection:
    try:
        return _open_when_free(path)
    except sqlite3.DatabaseError as exc:
        if not _is_damage(exc):
            raise
        return _replace_damaged(path, exc)


def _open_when_free(path: Path) -> sqlite3.Connection:
    give_up = time.monotonic() + BUSY_SECONDS
    pause = 0.005 * (1 + os.getpid() % 7)
    while True:
        try:
            return _open_once(path)
        except sqlite3.OperationalError as exc:
            if not _is_busy(exc) or time.monotonic() > give_up:
                raise
        time.sleep(pause)
        pause = min(pause * 1.5, 0.25)


def _open_once(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=BUSY_SECONDS, isolation_level=None, check_same_thread=False)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
        if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        if _schema_version(conn) != SCHEMA_VERSION:
            _upgrade(conn, path)
        return conn
    except BaseException:
        conn.close()
        raise


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[None, None, None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _upgrade(conn: sqlite3.Connection, path: Path) -> None:
    with transaction(conn):
        version = _schema_version(conn)
        if version > SCHEMA_VERSION:
            raise NewerState(
                f"{path} was written by a newer version of noredo (schema {version}). Upgrade noredo to use it."
            )
        if version == SCHEMA_VERSION:
            return
        for statement in _TABLES:
            conn.execute(statement)
        if "sig" not in {row[1] for row in conn.execute("PRAGMA table_info(cache)")}:
            conn.execute("ALTER TABLE cache ADD COLUMN sig BLOB")
        if version < 3:
            conn.execute("INSERT OR IGNORE INTO legacy_jobs SELECT DISTINCT job FROM items")
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


def _replace_damaged(path: Path, found: sqlite3.DatabaseError) -> sqlite3.Connection:
    guard = sqlite3.connect(path.with_name("recovery.lock"), timeout=BUSY_SECONDS, isolation_level=None)
    try:
        guard.execute("BEGIN EXCLUSIVE")
        healthy = _open_if_healthy(path)
        if healthy is not None:
            return healthy
        moved = _set_aside(path)
        conn = _open_when_free(path)
        saved = _salvage(moved, conn)
        kept = f" Progress for {saved:,} items was recovered from it." if saved else ""
        warn_once(
            f"corrupt:{moved}",
            f"{path} couldn't be read ({found}). It was moved to {moved.name} and a fresh one was started.{kept}",
        )
        return conn
    finally:
        guard.close()


def _open_if_healthy(path: Path) -> sqlite3.Connection | None:
    try:
        conn = _open_when_free(path)
    except sqlite3.DatabaseError as exc:
        if _is_damage(exc):
            return None
        raise
    try:
        if conn.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok":
            return conn
    except sqlite3.DatabaseError as exc:
        if not _is_damage(exc):
            conn.close()
            raise
    conn.close()
    return None


def _set_aside(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    moved = path.with_name(f"{path.name}.corrupt-{stamp}")
    copy = 1
    while moved.exists():
        copy += 1
        moved = path.with_name(f"{path.name}.corrupt-{stamp}-{copy}")
    for suffix in ("-shm", "-wal", ""):
        part = Path(f"{path}{suffix}")
        for attempt in range(40):
            try:
                os.replace(part, Path(f"{moved}{suffix}"))
            except FileNotFoundError:
                break
            except PermissionError as exc:
                if attempt == 39:
                    raise sqlite3.OperationalError(
                        f"{path} is damaged and another program still has it open; close that program and try again"
                    ) from exc
                time.sleep(0.05)
            else:
                break
    return moved


def _salvage(damaged: Path, conn: sqlite3.Connection) -> int:
    rows: list[tuple[object, ...]] = []
    old = sqlite3.connect(damaged, isolation_level=None)
    try:
        for row in old.execute(
            """SELECT job, item, status, attempts, error, label, updated FROM items
               WHERE status IN ('done', 'failed')"""
        ):
            rows.append(row)
    except sqlite3.Error:
        pass
    finally:
        old.close()
    if not rows:
        return 0
    try:
        with transaction(conn):
            conn.executemany("INSERT OR IGNORE INTO items VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            conn.execute("INSERT OR IGNORE INTO legacy_jobs SELECT DISTINCT job FROM items")
    except sqlite3.Error:
        return 0
    return len(rows)


def close_all() -> None:
    held: _Connections | None = getattr(_local, "held", None)
    if held is not None:
        held.close()
    _warned.clear()


atexit.register(close_all)


def done_items(conn: sqlite3.Connection, job: str) -> set[str]:
    return {row[0] for row in conn.execute("SELECT item FROM items WHERE job=? AND status='done'", (job,))}


def is_legacy(conn: sqlite3.Connection, job: str) -> bool:
    return conn.execute("SELECT 1 FROM legacy_jobs WHERE job=?", (job,)).fetchone() is not None


def saved_items(conn: sqlite3.Connection, job: str) -> set[str]:
    return {
        row[0]
        for row in conn.execute(
            "SELECT item FROM items JOIN results USING (job, item) WHERE job=? AND status='done'", (job,)
        )
    }


def result_get(conn: sqlite3.Connection, job: str, item: str) -> tuple[bytes, bytes] | None:
    row = conn.execute("SELECT value, sig FROM results WHERE job=? AND item=?", (job, item)).fetchone()
    return (row[0], row[1]) if row else None


def mark(
    conn: sqlite3.Connection,
    job: str,
    item: str,
    status: str,
    error: str | None,
    label: str | None,
    result: tuple[bytes, bytes] | None = None,
) -> None:
    if result is None:
        _mark(conn, job, item, status, error, label)
        return
    with transaction(conn):
        conn.execute("INSERT OR REPLACE INTO results (job, item, value, sig) VALUES (?, ?, ?, ?)", (job, item, *result))
        _mark(conn, job, item, status, error, label)


def _mark(conn: sqlite3.Connection, job: str, item: str, status: str, error: str | None, label: str | None) -> None:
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
    with transaction(conn):
        if job is None:
            conn.execute("DELETE FROM legacy_jobs")
            conn.execute("DELETE FROM results")
            return conn.execute("DELETE FROM items").rowcount
        conn.execute("DELETE FROM legacy_jobs WHERE job=?", (job,))
        conn.execute("DELETE FROM results WHERE job=?", (job,))
        return conn.execute("DELETE FROM items WHERE job=?", (job,)).rowcount


def cache_get(conn: sqlite3.Connection, name: str, code: str, args: str) -> tuple[bytes, bytes | None, float] | None:
    row = conn.execute(
        "SELECT value, sig, created FROM cache WHERE name=? AND code=? AND args=?", (name, code, args)
    ).fetchone()
    return (row[0], row[1], row[2]) if row else None


def cache_put(
    conn: sqlite3.Connection,
    name: str,
    code: str,
    args: str,
    value: bytes,
    sig: bytes | None = None,
    created: float | None = None,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO cache (name, code, args, value, created, sig) VALUES (?, ?, ?, ?, ?, ?)",
        (name, code, args, value, time.time() if created is None else created, sig),
    )


def cache_clear(conn: sqlite3.Connection, name: str | None = None, *, keep_code: str | None = None) -> int:
    if name is None:
        conn.execute("DELETE FROM versions")
        n = conn.execute("DELETE FROM cache").rowcount
    elif keep_code is None:
        conn.execute("DELETE FROM versions WHERE name=?", (name,))
        n = conn.execute("DELETE FROM cache WHERE name=?", (name,)).rowcount
    else:
        n = conn.execute("DELETE FROM cache WHERE name=? AND code<>?", (name, keep_code)).rowcount
    return n


def cache_prune(
    conn: sqlite3.Connection,
    *,
    older_than: float | None = None,
    old_code: bool = True,
    max_bytes: float | None = None,
) -> int:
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
    if max_bytes is not None:
        removed += conn.execute(
            """DELETE FROM cache WHERE rowid IN (
                   SELECT id FROM (
                       SELECT rowid AS id, SUM(LENGTH(value)) OVER (ORDER BY created DESC, rowid DESC) AS total
                       FROM cache
                   ) WHERE total > ?
               )""",
            (max_bytes,),
        ).rowcount
    return removed


def cache_summary(conn: sqlite3.Connection) -> list[tuple[str, int, int, int]]:
    return list(
        conn.execute(
            """SELECT name, COUNT(*), SUM(LENGTH(value)), COUNT(DISTINCT code)
               FROM cache GROUP BY name ORDER BY name"""
        )
    )


def cache_size(conn: sqlite3.Connection, name: str, code: str) -> tuple[int, int]:
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(LENGTH(value)), 0) FROM cache WHERE name=? AND code=?", (name, code)
    ).fetchone()
    return row[0], row[1]


def result_sizes(conn: sqlite3.Connection) -> dict[str, int]:
    return dict(conn.execute("SELECT job, SUM(LENGTH(value)) FROM results GROUP BY job"))


def version_seen(conn: sqlite3.Connection, name: str, code: str, parts: str) -> str | None:
    newest = "SELECT code, seen, parts FROM versions WHERE name=? ORDER BY seen DESC LIMIT 1"
    last = conn.execute(newest, (name,)).fetchone()
    if last is not None and last[0] == code:
        return None
    with transaction(conn):
        last = conn.execute(newest, (name,)).fetchone()
        seen = time.time() if last is None else max(time.time(), last[1] + 0.001)
        conn.execute(
            "INSERT OR REPLACE INTO versions (name, code, seen, parts) VALUES (?, ?, ?, ?)", (name, code, seen, parts)
        )
        conn.execute(
            """DELETE FROM versions WHERE name=? AND code NOT IN (
                   SELECT code FROM versions WHERE name=? ORDER BY seen DESC LIMIT ?
               )""",
            (name, name, KEPT_VERSIONS),
        )
    return None if last is None or last[0] == code else str(last[2])


def versions(conn: sqlite3.Connection) -> dict[str, list[tuple[float, str]]]:
    found: dict[str, list[tuple[float, str]]] = {}
    for name, seen, parts in conn.execute("SELECT name, seen, parts FROM versions ORDER BY name, seen DESC"):
        found.setdefault(name, []).append((seen, parts))
    return found


def vacuum(conn: sqlite3.Connection, patience: float = 2.0) -> bool:
    conn.execute(f"PRAGMA busy_timeout={int(patience * 1000)}")
    try:
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError as exc:
        if not _is_busy(exc):
            raise
        return False
    finally:
        conn.execute(f"PRAGMA busy_timeout={int(BUSY_SECONDS * 1000)}")
    return True
