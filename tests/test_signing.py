from __future__ import annotations

import os
import pickle
import sqlite3
import stat
import sys

import pytest

from noredo import _signing, _store, freshcache

TRIGGERED = []


class Payload:
    def __reduce__(self):
        return (TRIGGERED.append, ("pickle ran",))


@pytest.fixture
def key_dir(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    monkeypatch.delenv("NOREDO_KEY", raising=False)
    monkeypatch.setattr(_signing, "config_dir", lambda: folder)
    _signing.reset_for_tests()
    return folder


def test_a_planted_pickle_is_never_loaded(key_dir):
    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    assert f(1) == 1
    conn = _store.connect()
    name, (code, args) = f.cache_name, f.cache_key((1,), {})
    evil = pickle.dumps(Payload())
    _store.cache_put(conn, name, code, args, evil, b"forged-signature")
    assert f(1) == 1
    assert TRIGGERED == []
    assert calls == [1, 1]


def test_entries_signed_with_another_key_are_misses(key_dir, monkeypatch):
    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    monkeypatch.setenv("NOREDO_KEY", "someone-else")
    f(1)
    monkeypatch.delenv("NOREDO_KEY")
    f(1)
    f(1)
    assert calls == [1, 1]


def test_key_file_is_created_once_and_private(key_dir):
    first = _signing.key()
    path = key_dir / "key"
    assert path.read_bytes() == first
    _signing.reset_for_tests()
    assert _signing.key() == first
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_noredo_key_lets_machines_share_a_cache(tmp_path, monkeypatch):
    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    monkeypatch.setenv("NOREDO_KEY", "team-secret")
    monkeypatch.setattr(_signing, "config_dir", lambda: tmp_path / "machine-a")
    f(1)
    monkeypatch.setattr(_signing, "config_dir", lambda: tmp_path / "machine-b")
    _signing.reset_for_tests()
    f(1)
    assert calls == [1]


def test_unwritable_config_folder_warns_and_keeps_working(tmp_path, monkeypatch):
    blocker = tmp_path / "file-not-folder"
    blocker.write_text("x")
    monkeypatch.delenv("NOREDO_KEY", raising=False)
    monkeypatch.setattr(_signing, "config_dir", lambda: blocker / "noredo")
    _signing.reset_for_tests()

    @freshcache
    def f(x):
        return x * 2

    with pytest.warns(UserWarning, match="NOREDO_KEY"):
        assert f(2) == 4
    assert f(2) == 4


def test_version_one_databases_are_upgraded(tmp_path):
    state = tmp_path / "old"
    state.mkdir()
    conn = sqlite3.connect(state / "noredo.sqlite3")
    conn.executescript(
        """
        CREATE TABLE cache (name TEXT, code TEXT, args TEXT, value BLOB, created REAL,
                            PRIMARY KEY (name, code, args));
        INSERT INTO cache VALUES ('f', 'c', 'a', x'00', 0);
        PRAGMA user_version=1;
        """
    )
    conn.close()
    upgraded = _store.connect(state)
    columns = {row[1] for row in upgraded.execute("PRAGMA table_info(cache)")}
    assert "sig" in columns
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == _store.SCHEMA_VERSION
    assert _store.cache_get(upgraded, "f", "c", "a") == (b"\x00", None, 0)
