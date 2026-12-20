from __future__ import annotations

import os
import sqlite3

import pytest

from noredo import _store, remaining

LOOP = """
from noredo import remaining
for i in remaining(range(3), key="job"):
    print(i, flush=True)
"""


def test_state_lives_at_the_project_root_whatever_the_current_folder(project, tmp_path):
    (project.root / "pyproject.toml").write_text("[project]\nname='x'\n")
    (project.root / "scripts").mkdir()
    project.write("scripts/job.py", LOOP)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    first = project.run("scripts/job.py", cwd=elsewhere, env={"NOREDO_DIR": None})
    assert first.stdout.split() == ["0", "1", "2"]
    assert (project.root / ".noredo" / "noredo.sqlite3").exists()
    assert not (elsewhere / ".noredo").exists()

    second = project.run("scripts/job.py", cwd=project.root / "scripts", env={"NOREDO_DIR": None})
    assert second.stdout.split() == []


def test_without_project_markers_state_sits_next_to_the_script(project, tmp_path):
    project.write("job.py", LOOP)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    project.run("job.py", cwd=elsewhere, env={"NOREDO_DIR": None})
    assert (project.root / ".noredo").is_dir()
    assert (project.root / ".noredo" / ".gitignore").read_text() == "*\n"


def test_noredo_dir_overrides_the_project_root(project, tmp_path):
    (project.root / ".git").mkdir()
    project.write("job.py", LOOP)
    custom = tmp_path / "custom-state"
    project.run("job.py", env={"NOREDO_DIR": str(custom)})
    assert (custom / "noredo.sqlite3").exists()
    assert not (project.root / ".noredo").exists()


def test_project_root_walks_up_to_the_nearest_marker(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    deep = tmp_path / "repo" / "a" / "b"
    deep.mkdir(parents=True)
    assert _store.project_root(deep) == tmp_path / "repo"


def test_newer_schema_is_refused_with_a_clear_message(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    conn = sqlite3.connect(state / "noredo.sqlite3")
    conn.execute(f"PRAGMA user_version={_store.SCHEMA_VERSION + 1}")
    conn.close()
    with pytest.raises(RuntimeError, match="newer version of noredo"):
        _store.connect(state)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_forked_child_opens_its_own_connection():
    list(remaining([1, 2], key="parent"))
    parent_conn = _store.connect()
    pid = os.fork()
    if pid == 0:
        try:
            child_conn = _store.connect()
            ok = child_conn is not parent_conn
            list(remaining([3], key="child"))
            os._exit(0 if ok else 1)
        except BaseException:
            os._exit(2)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    assert list(remaining([3], key="child")) == []
    assert _store.connect() is parent_conn


def test_threads_get_their_own_connections():
    import threading

    seen = []
    main = _store.connect()

    def worker():
        seen.append(_store.connect())

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert seen and seen[0] is not main
