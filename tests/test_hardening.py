from __future__ import annotations

import sqlite3
import sys
import warnings

import pytest

from noredo import _store, freshcache, remaining
from noredo._fingerprint import UnhashableArgument


def test_corrupt_database_is_set_aside_and_replaced(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "noredo.sqlite3").write_bytes(b"this is not a database" * 100)
    with pytest.warns(RuntimeWarning, match="moved to"):
        assert list(remaining([1, 2], key="job", dir=state)) == [1, 2]
    assert list(remaining([1, 2], key="job", dir=state)) == []
    assert any(p.name.startswith("noredo.sqlite3.corrupt-") for p in state.iterdir())


def test_a_database_that_cant_be_opened_is_not_mistaken_for_corruption(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    db = state / "noredo.sqlite3"
    db.write_bytes(b"")
    real_connect = sqlite3.connect

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(sqlite3, "connect", refuse)
    with pytest.raises(sqlite3.OperationalError):
        _store.connect(state)
    monkeypatch.setattr(sqlite3, "connect", real_connect)
    assert db.exists()
    assert not any(p.name.startswith("noredo.sqlite3.corrupt-") for p in state.iterdir())


def test_cache_read_errors_fall_back_to_computing(monkeypatch):
    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(_store, "cache_get", broken)
    monkeypatch.setattr(_store, "cache_put", broken)
    with pytest.warns(RuntimeWarning):
        assert f(1) == 1
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert f(1) == 1
    assert calls == [1, 1]


def test_progress_write_errors_warn_once_and_the_loop_continues(monkeypatch):
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(_store, "mark", broken)
    with pytest.warns(RuntimeWarning, match="couldn't save progress") as caught:
        assert list(remaining(range(5), key="ro")) == [0, 1, 2, 3, 4]
    assert len([w for w in caught if "progress" in str(w.message)]) == 1


def test_wrong_arguments_raise_the_normal_python_error():
    @freshcache
    def f(a, b):
        return a + b

    with pytest.raises(TypeError, match="missing 1 required positional argument"):
        f(1)
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        f(1, 2, c=3)


def test_recursive_cached_functions():
    @freshcache
    def fib(n):
        return n if n < 2 else fib(n - 1) + fib(n - 2)

    assert fib(60) == 1548008755920


def test_returned_values_are_copies_and_safe_to_mutate():
    @freshcache
    def make():
        return {"items": [1]}

    make()
    first = make()
    first["items"].append(2)
    assert make() == {"items": [1]}


def test_items_that_cant_be_fingerprinted_explain_id():
    with pytest.raises(UnhashableArgument, match="id="):
        list(remaining([(x for x in [])], key="gen"))


def test_noredo_quiet_silences_the_resume_message(monkeypatch, capsys):
    list(remaining([1, 2], key="q"))
    monkeypatch.setenv("NOREDO_QUIET", "1")
    list(remaining([1, 2], key="q"))
    assert capsys.readouterr().err == ""


def test_unicode_keys_items_and_names():
    @freshcache(name="résumé.naïve")
    def f(x):
        return x[::-1]

    assert f("日本語テキスト") == "トスキテ語本日"
    assert list(remaining(["ü", "🙂"], key="ключ")) == ["ü", "🙂"]
    assert list(remaining(["ü", "🙂"], key="ключ")) == []


def test_none_and_falsy_items_are_tracked():
    items = [None, 0, "", False, [], {}]
    assert list(remaining(items, key="falsy")) == items
    assert list(remaining(items, key="falsy")) == []


def test_equal_numbers_of_different_types_are_different_items():
    assert len(list(remaining([1, 1.0, True, "1"], key="types"))) == 4


@pytest.mark.skipif(sys.platform == "win32", reason="chmod can't make a folder read-only on Windows")
def test_read_only_state_folder_does_not_break_cached_functions(tmp_path):
    import os
    import stat

    state = tmp_path / "ro"
    state.mkdir()
    (state / ".gitignore").write_text("*\n")
    os.chmod(state, stat.S_IRUSR | stat.S_IXUSR)
    try:

        @freshcache(dir=state)
        def f(x):
            return x + 1

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                assert f(1) == 2
            except sqlite3.OperationalError:
                pytest.fail("a read-only state folder raised instead of warning")
    finally:
        os.chmod(state, stat.S_IRWXU)
