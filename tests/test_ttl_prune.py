from __future__ import annotations

import datetime as dt
import time

import pytest

from noredo import _duration, _store, freshcache
from noredo.__main__ import main


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (30, 30.0),
        (1.5, 1.5),
        ("45s", 45.0),
        ("10m", 600.0),
        ("2h", 7200.0),
        ("7d", 604800.0),
        ("1w", 604800.0),
        (" 3 H ", 10800.0),
        (dt.timedelta(minutes=2), 120.0),
        (None, None),
    ],
)
def test_durations(value, expected):
    assert _duration.seconds(value) == expected


@pytest.mark.parametrize("value", ["soon", "10y", "-5m", 0, -1, "0s"])
def test_bad_durations_are_rejected(value):
    with pytest.raises(ValueError):
        _duration.seconds(value)


def test_bad_duration_types_are_rejected():
    with pytest.raises(TypeError):
        _duration.seconds(True)
    with pytest.raises(TypeError):
        _duration.seconds([1])


def test_ttl_recomputes_after_expiry(monkeypatch):
    now = {"t": 1_000_000.0}
    monkeypatch.setattr(time, "time", lambda: now["t"])
    calls = []

    @freshcache(ttl="1h")
    def price(item):
        calls.append(item)
        return len(calls)

    assert price("tea") == 1
    now["t"] += 1800
    assert price("tea") == 1
    now["t"] += 1801
    assert price("tea") == 2
    assert price("tea") == 2


def test_ttl_is_checked_when_decorating():
    with pytest.raises(ValueError):

        @freshcache(ttl="forever")
        def f(): ...


def test_prune_keeps_only_the_newest_code_version(monkeypatch, capsys):
    conn = _store.connect()
    clock = {"t": 100.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    for code in ("old", "older"):
        _store.cache_put(conn, "mod.f", code, "a", b"x")
        _store.cache_put(conn, "mod.f", code, "b", b"x")
        clock["t"] -= 10
    clock["t"] = 200.0
    _store.cache_put(conn, "mod.f", "new", "a", b"x")
    _store.cache_put(conn, "mod.g", "only", "a", b"x")

    assert main(["prune"]) == 0
    assert "Deleted 4 results." in capsys.readouterr().out
    left = sorted(conn.execute("SELECT name, code FROM cache"))
    assert left == [("mod.f", "new"), ("mod.g", "only")]


def test_prune_older_than(monkeypatch, capsys):
    conn = _store.connect()
    real = time.time()
    monkeypatch.setattr(time, "time", lambda: real - 40 * 86400)
    _store.cache_put(conn, "mod.f", "c", "old", b"x")
    monkeypatch.setattr(time, "time", lambda: real)
    _store.cache_put(conn, "mod.f", "c", "new", b"x")
    assert main(["prune", "--older-than", "30d", "--keep-old-code"]) == 0
    assert "Deleted 1 result." in capsys.readouterr().out
    assert [r[0] for r in conn.execute("SELECT args FROM cache")] == ["new"]


def test_prune_rejects_bad_ages():
    with pytest.raises(SystemExit):
        main(["prune", "--older-than", "lots"])


def test_status_uses_singular_and_plural_words(capsys):
    @freshcache
    def once(x):
        return x

    once(1)
    main(["status"])
    out = capsys.readouterr().out
    assert " 1 result " in out
    assert "(1 code version)" in out
    assert "1 results" not in out


def test_version_flag(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "noredo" in capsys.readouterr().out
