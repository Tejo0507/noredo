from __future__ import annotations

import json
import logging

import pytest

from noredo import _signing, _store, freshcache
from noredo.__main__ import main
from noredo._why import changes

SCRIPT = """
import logging
from helpers import clean
from noredo import freshcache

{logging}

@freshcache
def work(text):
    return clean(text)

if __name__ == "__main__":
    print(work("Hello"), work.cache_info().misses)
"""

HELPERS = """
LIMIT = {limit}

def clean(text):
    return text[:LIMIT]
"""


def write(project, limit, log=""):
    project.write("main.py", SCRIPT.format(logging=log))
    project.write("helpers.py", HELPERS.format(limit=limit))


def test_why_names_what_changed_in_another_file(project, capsys):
    write(project, 3)
    assert project.run().stdout.split() == ["Hel", "1"]
    assert main(["why"]) == 0
    assert "no changes since" in capsys.readouterr().out
    write(project, 4)
    assert project.run().stdout.split() == ["Hell", "1"]
    assert main(["why", "main.work"]) == 0
    out = capsys.readouterr().out
    assert "helpers.LIMIT changed" in out
    assert "helpers.clean changed" not in out


def test_the_reason_is_logged_for_programs_that_log(project):
    log = "logging.basicConfig(level=logging.INFO)"
    write(project, 3, log)
    assert "INFO:noredo" not in project.run().stderr
    assert "INFO:noredo" not in project.run().stderr
    write(project, 4, log)
    err = project.run().stderr
    assert "main.work changed, so its results are computed again: helpers.LIMIT changed" in err


def test_going_back_to_earlier_code_is_the_newest_change(project, capsys):
    for limit in (3, 4, 3):
        write(project, limit)
        project.run()
    rows = _store.connect().execute("SELECT COUNT(*) FROM versions").fetchone()
    assert rows == (2,)
    assert project.run().stdout.split() == ["Hel", "0"]
    main(["why"])
    assert "helpers.LIMIT changed" in capsys.readouterr().out


def test_only_a_few_versions_are_remembered():
    conn = _store.connect()
    for n in range(12):
        _store.version_seen(conn, "f", f"code {n}", json.dumps({"f": str(n)}))
    history = _store.versions(conn)["f"]
    assert len(history) == _store.KEPT_VERSIONS
    assert json.loads(history[0][1]) == {"f": "11"}
    assert _store.version_seen(conn, "f", "code 12", "{}") == json.dumps({"f": "11"})
    assert _store.version_seen(conn, "f", "code 12", "{}") is None


def test_changes_are_described_by_kind():
    before = {
        "app.f": "1",
        "app.g": "1",
        "app.h": "1",
        "openai (library)": "1.2",
        "old (library)": "3",
        "Python": "3.13",
    }
    after = {
        "app.f": "2",
        "app.g": "1",
        "app.k": "1",
        "openai (library)": "1.3",
        "new (library)": "4",
        "Python": "3.14",
    }
    assert changes(before, after) == [
        "app.f changed",
        "Python went from 3.13 to 3.14",
        "new 4 is new",
        "old 3 isn't used any more",
        "openai went from 1.2 to 1.3",
        "app.k is new",
        "app.h isn't used any more",
    ]
    assert changes(before, before) == ["something it uses changed"]


def test_the_history_cannot_be_used_to_guess_values(monkeypatch):
    password = "hunter2"

    @freshcache(name="ask")
    def ask(question):
        return len(password) + len(question)

    def stored():
        return json.loads(_store.connect().execute("SELECT parts FROM versions").fetchone()[0])

    ask("a private question")
    first = stored()
    known = ask.__noredo__.code().parts
    label = next(label for label in first if label.endswith("ask"))
    assert "hunter2" not in json.dumps(first)
    assert first[label] != known[label]
    ask.cache_clear()
    monkeypatch.setenv("NOREDO_KEY", "another key")
    _signing.reset_for_tests()
    ask.__noredo__._noted = ""
    ask("a private question")
    assert stored()[label] != first[label]


def test_clearing_a_function_forgets_its_history(capsys):
    @freshcache(name="one")
    def one(x):
        return x

    @freshcache(name="two")
    def two(x):
        return x

    one(1)
    two(1)
    one.cache_clear()
    assert list(_store.versions(_store.connect())) == ["two"]
    main(["clear-cache"])
    assert _store.versions(_store.connect()) == {}


def test_why_without_anything_to_show(capsys, tmp_path):
    assert main(["why"]) == 0
    assert "No cached functions" in capsys.readouterr().out
    assert main(["why", "nothing"]) == 1
    assert "No cached function named" in capsys.readouterr().err
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("level", [logging.INFO])
def test_logging_problems_with_the_state_do_not_stop_the_call(monkeypatch, level):
    import sqlite3

    def broken(*args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(_store, "version_seen", broken)

    @freshcache
    def work(x):
        return x + 1

    assert work(1) == 2
