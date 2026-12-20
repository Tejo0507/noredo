from __future__ import annotations

import asyncio
import os
import time

import pytest

from noredo import freshcache
from noredo._fingerprint import UnhashableArgument


def test_reuses_results_for_equal_arguments():
    calls = []

    @freshcache
    def square(x, power=2):
        calls.append(x)
        return x**power

    assert square(3) == 9
    assert square(3) == 9
    assert square(x=3) == 9
    assert square(3, power=2) == 9
    assert calls == [3]
    assert square(4) == 16
    assert square(3, power=3) == 27
    assert calls == [3, 4, 3]


def test_exceptions_are_not_cached():
    calls = []

    @freshcache
    def fails(x):
        calls.append(x)
        raise ValueError

    for _ in range(2):
        with pytest.raises(ValueError):
            fails(1)
    assert calls == [1, 1]


def test_ignore_leaves_arguments_out_of_the_key():
    calls = []

    @freshcache(ignore=["session"])
    def fetch(url, session):
        calls.append(url)
        return url.upper()

    assert fetch("a", object()) == "A"
    assert fetch("a", object()) == "A"
    assert calls == ["a"]


def test_ignore_rejects_unknown_names():
    with pytest.raises(ValueError, match="sesion"):

        @freshcache(ignore=["sesion"])
        def fetch(url, session): ...


def test_unhashable_argument_explains_the_fix():
    @freshcache
    def f(x):
        return 1

    with pytest.raises(UnhashableArgument, match="ignore"):
        f(x for x in range(3))


def test_path_argument_tracks_file_changes(tmp_path):
    calls = []
    data = tmp_path / "data.txt"
    data.write_text("one")

    @freshcache
    def read(p):
        calls.append(1)
        return p.read_text()

    assert read(data) == "one"
    assert read(data) == "one"
    time.sleep(0.01)
    data.write_text("two!")
    os.utime(data, ns=(time.time_ns(), time.time_ns() + 10_000_000))
    assert read(data) == "two!"
    assert len(calls) == 2


def test_async_functions():
    calls = []

    @freshcache
    async def ask(q):
        calls.append(q)
        await asyncio.sleep(0)
        return f"answer to {q}"

    assert asyncio.run(ask("x")) == "answer to x"
    assert asyncio.run(ask("x")) == "answer to x"
    assert calls == ["x"]


def test_disable_env_var(monkeypatch):
    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    monkeypatch.setenv("NOREDO_DISABLE", "1")
    f(1)
    f(1)
    assert calls == [1, 1]


def test_cache_clear():
    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    f(1)
    f.cache_clear()
    f(1)
    assert calls == [1, 1]


def test_unreadable_stored_value_is_a_miss():
    from noredo import _store

    calls = []

    @freshcache
    def f(x):
        calls.append(x)
        return x

    f(1)
    _store.cache_put(_store.connect(), f.cache_name, *f.cache_key((1,), {}), b"not a pickle")
    assert f(1) == 1
    assert calls == [1, 1]


def test_cache_clear_stale_only_keeps_current_results():
    from noredo import _store

    @freshcache
    def f(x):
        return x

    f(1)
    conn = _store.connect()
    _store.cache_put(conn, f.cache_name, "old-code-version", "args", b"x")
    assert f.cache_clear(stale_only=True) == 1
    assert _store.cache_summary(conn)[0][1] == 1


def test_status_and_clear_cache_cli(capsys):
    from noredo.__main__ import main

    @freshcache
    def f(x):
        return x

    f(1)
    f(2)
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert f.cache_name in out
    assert "2 results" in out
    assert main(["clear-cache"]) == 0
    assert "Deleted 2 results." in capsys.readouterr().out


def test_unpicklable_result_warns_and_still_returns():
    @freshcache
    def make():
        return lambda: 1

    with pytest.warns(UserWarning, match="can't be saved"):
        assert make()() == 1


MAIN = """
from noredo import freshcache
from helpers import clean
import textutils

RATE = 3

@freshcache
def process(x):
    print("COMPUTED", flush=True)
    return clean(x) * RATE + textutils.score(x)

print("RESULT", process("  hi "))
"""

HELPERS = """
def clean(s):
    return normalize(s)

def normalize(s):
    return s.strip()
"""

TEXTUTILS = """
def score(s):
    return str(len(s))
"""


def setup_project(project):
    project.write("main.py", MAIN)
    project.write("helpers.py", HELPERS)
    project.write("textutils.py", TEXTUTILS)


def computed(proc) -> bool:
    return "COMPUTED" in proc.stdout


def test_second_run_is_served_from_disk(project):
    setup_project(project)
    first = project.run()
    assert computed(first)
    second = project.run()
    assert not computed(second)
    assert first.stdout.splitlines()[-1] == second.stdout.splitlines()[-1]


def test_change_in_function_called_two_levels_down_invalidates(project):
    setup_project(project)
    project.run()
    project.write("helpers.py", HELPERS.replace("s.strip()", "s.strip().upper()"))
    proc = project.run()
    assert computed(proc)
    assert "HIHIHI" in proc.stdout


def test_change_in_module_attribute_function_invalidates(project):
    setup_project(project)
    project.run()
    project.write("textutils.py", TEXTUTILS.replace("len(s)", "len(s) * 2"))
    assert computed(project.run())


def test_change_in_module_constant_invalidates(project):
    setup_project(project)
    project.run()
    project.write("main.py", MAIN.replace("RATE = 3", "RATE = 4"))
    assert computed(project.run())


def test_comments_blank_lines_and_moving_code_do_not_invalidate(project):
    setup_project(project)
    project.run()
    moved = "# a comment\n\n\n" + HELPERS.replace("def normalize", "# explain\ndef normalize")
    project.write("helpers.py", moved)
    project.write("main.py", "\n\n# top comment\n" + MAIN)
    assert not computed(project.run())


def test_editing_an_unrelated_function_does_not_invalidate(project):
    setup_project(project)
    project.run()
    project.write("helpers.py", HELPERS + "\ndef unused():\n    return 42\n")
    assert not computed(project.run())


def test_methods_of_your_classes_count(project):
    project.write(
        "main.py",
        """
        from noredo import freshcache

        class Scorer:
            def score(self, x):
                return x + 1

        @freshcache
        def go(x):
            print("COMPUTED", flush=True)
            return Scorer().score(x)

        print(go(1))
        """,
    )
    project.run()
    assert not computed(project.run())
    project.write(
        "main.py",
        (project.root / "main.py").read_text().replace("x + 1", "x + 2"),
    )
    assert computed(project.run())
