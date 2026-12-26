from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest
from conftest import SRC

from noredo import _store, freshcache, remaining
from noredo.__main__ import main


def fail(message):
    def work(item):
        raise ValueError(message)

    return work


@pytest.mark.parametrize(
    "command",
    [["status"], ["status", "--json"], ["why"], ["failures", "x"], ["reset", "--all"], ["clear-cache"], ["prune"]],
)
def test_looking_never_creates_state(tmp_path, command, capsys):
    main(command)
    assert not (tmp_path / "state").exists()


def test_status_survives_a_terminal_that_cannot_show_the_text(tmp_path):
    remaining(["🎉", "ok"], key="party 🎉").run(fail("broken → badly"), errors="skip")
    _store.close_all()
    proc = subprocess.run(
        [sys.executable, "-m", "noredo", "status"],
        env={
            "PYTHONPATH": SRC,
            "PYTHONIOENCODING": "cp1252",
            "NOREDO_DIR": str(tmp_path / "state"),
            "SYSTEMROOT": "C:\\Windows",
        },
        capture_output=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert b"party \\U0001f389" in proc.stdout
    assert b"broken \\u2192 badly" in proc.stdout


def test_text_from_items_cannot_control_the_terminal(capsys):
    remaining(["a"], key="job\x1b[2J").run(fail("red \x1b[31m\nsecond line\x07"), errors="skip")
    main(["status"])
    main(["failures", "job\x1b[2J"])
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "\x07" not in out
    assert "red \\x1b[31m second line\\x07" in out


def test_failures_lists_every_failed_item(capsys):
    remaining(range(12), key="job").run(fail("x" * 500), errors="skip")
    assert main(["failures", "job"]) == 0
    out = capsys.readouterr().out
    assert out.count("failed x1") == 12
    assert "x" * 500 in out
    assert main(["failures", "job", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 12
    assert set(rows[0]) == {"label", "attempts", "error"}


def test_failures_of_a_clean_or_unknown_job(capsys):
    list(remaining([1], key="job"))
    assert main(["failures", "job"]) == 0
    assert "No failed items in job." in capsys.readouterr().out
    assert main(["failures", "jbo"]) == 1
    assert "No job named 'jbo'" in capsys.readouterr().err


def test_resetting_an_unknown_job_says_so_but_succeeds(capsys):
    list(remaining([1], key="job"))
    assert main(["reset", "jbo"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "Forgot 0 items.\n"
    assert "No job named 'jbo'" in captured.err


def test_status_shows_how_much_map_saved(capsys):
    list(remaining([1], key="job").map(lambda n: "x" * 5000))
    main(["status"])
    assert "4.9 KB of results" in capsys.readouterr().out
    main(["status", "--json"])
    assert json.loads(capsys.readouterr().out)["jobs"][0]["result_bytes"] > 5000


def test_prune_to_a_size_deletes_the_oldest_results(monkeypatch, capsys):
    @freshcache
    def work(n):
        return b"x" * 1000

    now = time.time()
    for n in range(10):
        monkeypatch.setattr("time.time", lambda n=n: now + n)
        work(n)
    assert main(["prune", "--max-size", "3.5KB"]) == 0
    assert "Deleted 7 results." in capsys.readouterr().out
    hits = work.cache_info().hits
    work(9)
    assert work.cache_info().hits == hits + 1


@pytest.mark.parametrize("option", [["--max-size", "big"], ["--older-than", "old"], ["--max-size", "-1"]])
def test_prune_explains_values_it_cannot_read(option, capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["prune", *option])
    assert stopped.value.code == 2
    assert "can't read" in capsys.readouterr().err


def test_state_from_a_newer_version_is_one_clear_line(capsys):
    conn = _store.connect()
    conn.execute("PRAGMA user_version=99")
    _store.close_all()
    assert main(["status"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("noredo: ")
    assert "Upgrade noredo" in err
    assert err.count("\n") == 1


def test_a_busy_database_does_not_stop_a_cleanup(tmp_path, capsys, monkeypatch):
    @freshcache
    def work(n):
        return n

    work(1)
    other = sqlite3.connect(tmp_path / "state" / _store.FILE_NAME, isolation_level=None)
    try:
        real = _store.vacuum
        monkeypatch.setattr(_store, "vacuum", lambda conn: real(conn, patience=0.1))
        other.execute("BEGIN")
        other.execute("SELECT COUNT(*) FROM cache").fetchone()
        started = time.monotonic()
        assert main(["clear-cache"]) == 0
        assert time.monotonic() - started < 10
    finally:
        other.close()
    assert "Deleted 1 result." in capsys.readouterr().out


def test_a_closed_pipe_is_not_an_error_message(tmp_path):
    remaining(range(3000), key="job").run(fail("no"), errors="skip")
    _store.close_all()
    proc = subprocess.Popen(
        [sys.executable, "-m", "noredo", "failures", "job"],
        env={**os.environ, "PYTHONPATH": SRC, "NOREDO_DIR": str(tmp_path / "state")},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    proc.stdout.readline()
    proc.stdout.close()
    err = proc.stderr.read()
    proc.stderr.close()
    proc.wait(30)
    assert b"Traceback" not in err
