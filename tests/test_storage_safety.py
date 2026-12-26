from __future__ import annotations

import gc
import os
import sqlite3
import subprocess
import sys
import threading
import time
import warnings

import pytest
from conftest import SRC

from noredo import _signing, _store, freshcache, remaining

VERSION_ONE = """
CREATE TABLE items (job TEXT NOT NULL, item TEXT NOT NULL, status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, error TEXT, label TEXT, updated REAL NOT NULL, PRIMARY KEY (job, item));
CREATE TABLE cache (name TEXT NOT NULL, code TEXT NOT NULL, args TEXT NOT NULL, value BLOB NOT NULL,
    created REAL NOT NULL, PRIMARY KEY (name, code, args));
PRAGMA user_version=1;
"""

WORKER = """
import sys, time
from noredo import remaining
start, n = float(sys.argv[1]), int(sys.argv[2])
while time.time() < start:
    pass
for item in remaining(range(n * 100, n * 100 + 40), key="shared"):
    pass
"""


def fresh(state):
    pass


def old_version(state):
    conn = sqlite3.connect(state / _store.FILE_NAME)
    conn.executescript(VERSION_ONE)
    conn.close()


def corrupt(state):
    (state / _store.FILE_NAME).write_bytes(b"not a database" * 500)


@pytest.mark.parametrize("prepare", [fresh, old_version, corrupt])
def test_processes_that_start_together_all_work(tmp_path, prepare):
    state = tmp_path / "shared-state"
    state.mkdir()
    prepare(state)
    env = {**os.environ, "PYTHONPATH": SRC, "NOREDO_DIR": str(state)}
    start = str(time.time() + 1.5)
    workers = [
        subprocess.Popen([sys.executable, "-c", WORKER, start, str(n)], env=env, stderr=subprocess.PIPE, text=True)
        for n in range(5)
    ]
    for worker in workers:
        _, err = worker.communicate(timeout=100)
        assert worker.returncode == 0, err
    assert len(_store.done_items(_store.connect(state), "shared")) == 200


def damage_later_pages(path):
    size = path.stat().st_size
    with path.open("r+b") as file:
        file.seek(size // 2)
        file.write(b"\xff" * (size - size // 2))


def test_progress_is_recovered_from_a_partly_damaged_file(tmp_path):
    state = tmp_path / "state"
    for _ in remaining(range(3000), key="job", dir=state):
        pass
    _store.close_all()
    damage_later_pages(state / _store.FILE_NAME)
    with pytest.warns(RuntimeWarning, match="was recovered from it"):
        left = list(remaining(range(3000), key="job", dir=state))
    assert 0 < len(left) < 3000
    assert list(remaining(range(3000), key="job", dir=state)) == []


def test_a_healthy_file_is_never_set_aside(tmp_path):
    state = tmp_path / "state"
    list(remaining([1, 2], key="job", dir=state))
    conn = _store._replace_damaged(state / _store.FILE_NAME, sqlite3.DatabaseError("false alarm"))
    assert len(_store.done_items(conn, "job")) == 2
    conn.close()
    assert not [p for p in state.iterdir() if "corrupt" in p.name]


def test_a_relative_state_folder_does_not_move_with_the_current_folder(tmp_path, monkeypatch):
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    for _ in remaining([1, 2, 3], key="job", dir="mine"):
        os.chdir(tmp_path / "elsewhere")
    monkeypatch.chdir(tmp_path)
    assert list(remaining([1, 2, 3], key="job", dir="mine")) == []
    assert not (tmp_path / "elsewhere" / "mine").exists()


def test_changing_noredo_dir_moves_decorated_functions_too(tmp_path, monkeypatch):
    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    f(1)
    monkeypatch.setenv("NOREDO_DIR", str(tmp_path / "other"))
    f(1)
    f(1)
    assert calls == [1, 1]
    assert (tmp_path / "other" / _store.FILE_NAME).exists()


def test_an_impossible_state_folder_does_not_break_cached_functions(tmp_path):
    (tmp_path / "file").write_text("")

    @freshcache(dir=tmp_path / "file" / "state")
    def f(x):
        return x * 2

    with pytest.warns(RuntimeWarning):
        assert f(2) == 4


def test_connections_of_finished_threads_are_closed():
    @freshcache
    def f(x):
        return x

    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        thread = threading.Thread(target=f, args=(1,))
        thread.start()
        thread.join()
        gc.collect()
    assert not [w for w in seen if issubclass(w.category, ResourceWarning)]


@pytest.mark.parametrize("content", [b"", b"short"])
def test_a_truncated_key_file_is_replaced(tmp_path, content):
    path = tmp_path / "key"
    path.write_bytes(content)
    key = _signing._load_or_create(path)
    assert len(key) == _signing.KEY_BYTES
    assert _signing._load_or_create(path) == key
    assert [p.name for p in tmp_path.iterdir() if "key" in p.name] == ["key"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_a_readable_key_file_is_made_private(tmp_path):
    path = tmp_path / "key"
    path.write_bytes(b"k" * 32)
    path.chmod(0o644)
    _signing._load_or_create(path)
    assert path.stat().st_mode & 0o077 == 0


def test_the_saved_time_cannot_be_edited_to_outlive_a_ttl():
    calls = []

    @freshcache(ttl="1h")
    def f(x):
        calls.append(x)
        return x

    f(1)
    _store.connect().execute("UPDATE cache SET created = created + 1000000")
    f(1)
    assert calls == [1, 1]
