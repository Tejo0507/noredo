from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import threading
import time

import pytest
from conftest import SRC, environment_without_coverage

from noredo import _store, remaining


def finished(key):
    return len(_store.done_items(_store.connect(), key))


def test_repeated_items_run_once_however_the_job_is_run():
    looped, called, threaded, awaited = [], [], [], []
    for item in remaining([1, 1, 2], key="a"):
        looped.append(item)
    remaining([1, 1, 2], key="b").run(called.append)
    remaining([1, 1, 2], key="c").run(threaded.append, workers=4)

    async def note(item):
        awaited.append(item)

    remaining([1, 1, 2], key="d").run(note, workers=4)
    assert looped == called == sorted(threaded) == sorted(awaited) == [1, 2]
    assert len(remaining([1, 1, 2], key="e")) == 2


def test_a_list_that_changes_after_len_is_still_tracked_correctly():
    items = [1000, 2000, 3000]
    job = remaining(items, key="job")
    assert len(job) == 3
    items.insert(0, 500)
    for item in job:
        if item == 1000:
            break
    assert list(remaining(items, key="job")) == [1000, 2000, 3000]


def test_work_in_progress_is_recorded_when_the_source_fails():
    both_running = threading.Barrier(3)

    def source():
        yield 1
        yield 2
        both_running.wait(5)
        raise OSError("connection lost")

    def work(item):
        both_running.wait(5)
        time.sleep(0.1)

    with pytest.raises(OSError, match="connection lost"):
        remaining(source(), key="job").run(work, workers=2)
    assert finished("job") == 2


def test_async_work_in_progress_is_recorded_when_the_source_fails():
    async def source():
        yield 1
        yield 2
        await asyncio.sleep(0.02)
        raise OSError("connection lost")

    async def work(item):
        await asyncio.sleep(0.1)

    with pytest.raises(OSError, match="connection lost"):
        remaining(source(), key="job").run(work, workers=3)
    assert finished("job") == 2


def test_cancelling_arun_keeps_finished_items_and_cancels_the_rest():
    cancelled = []

    async def work(item):
        try:
            await asyncio.sleep(0 if item < 3 else 30)
        except asyncio.CancelledError:
            cancelled.append(item)
            raise

    async def main():
        run = asyncio.ensure_future(remaining(range(6), key="job").arun(work, workers=6))
        await asyncio.sleep(0.2)
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

    asyncio.run(main())
    assert finished("job") == 3
    assert sorted(cancelled) == [3, 4, 5]


async def fetch(item):
    raise AssertionError("never awaited")


def produce(item):
    yield item


@pytest.mark.parametrize("workers", [1, 3])
@pytest.mark.parametrize(
    ("fn", "problem"),
    [(lambda item: fetch(item), "never awaited"), (produce, "uses yield")],
    ids=["coroutine", "yield"],
)
def test_a_function_that_ran_nothing_is_never_recorded_as_done(fn, problem, workers):
    with pytest.raises(TypeError, match=problem):
        remaining([1, 2], key="job").run(fn, workers=workers, retries=3, errors="skip")
    assert finished("job") == 0


def test_arun_awaits_what_a_plain_function_returns():
    done = []

    async def work(item):
        done.append(item)

    asyncio.run(remaining([1, 2], key="job").arun(lambda item: work(item)))
    assert sorted(done) == [1, 2]


INTERRUPTED = """
import sys, time
from noredo import remaining

def work(item):
    print("started", item, flush=True)
    time.sleep(1.0)

remaining(range(100), key="job").run(work, workers=3, retries=5, delay=60)
"""


def test_ctrl_c_records_the_items_that_were_running():
    windows = sys.platform == "win32"
    proc = subprocess.Popen(
        [sys.executable, "-c", INTERRUPTED],
        env=environment_without_coverage(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0,
    )
    for _ in range(3):
        assert proc.stdout.readline().startswith("started")
    proc.send_signal(signal.CTRL_BREAK_EVENT if windows else signal.SIGINT)
    out, err = proc.communicate(timeout=30)
    if windows:
        assert proc.returncode != 0
        return
    assert "KeyboardInterrupt" in err
    assert "finishing 3 items already running" in err
    assert finished("job") == 3 + out.count("started")


def test_an_interrupt_while_waiting_lets_running_items_finish(monkeypatch, capsys):
    from noredo import _runner

    started = threading.Barrier(3)
    real_next = _runner._next

    def interrupt(ready):
        started.wait(5)
        monkeypatch.setattr(_runner, "_next", real_next)
        raise KeyboardInterrupt

    def work(item):
        started.wait(5)
        time.sleep(0.1)

    monkeypatch.setattr(_runner, "_next", interrupt)
    with pytest.raises(KeyboardInterrupt):
        remaining(range(50), key="job").run(work, workers=2)
    assert finished("job") == 2
    assert "finishing" in capsys.readouterr().err


INTERRUPTED_ANYWHERE = """
import _thread, random, sys, threading, time
from noredo import _store, remaining

ran = []

def work(item):
    ran.append(item)

def interrupt():
    time.sleep(random.random() * 0.02)
    _thread.interrupt_main()

for n in range(int(sys.argv[1])):
    ran.clear()
    try:
        threading.Thread(target=interrupt).start()
        remaining(range(400), key=f"job{n}", quiet=True).run(work, workers=4)
        while True:
            time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    time.sleep(0.02)
    recorded = len(_store.done_items(_store.connect(), f"job{n}"))
    assert recorded == len(ran), (n, recorded, len(ran))
print("ok")
"""


def test_an_interrupt_at_any_moment_never_loses_an_item_or_hangs():
    proc = subprocess.run(
        [sys.executable, "-c", INTERRUPTED_ANYWHERE, "40"],
        env=environment_without_coverage(),
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert proc.stdout.strip() == "ok", proc.stderr


TWO_LOOPS = """
import sys
from noredo import remaining

def job(first):
    if first:
        for _ in remaining([1, 2, 3]):
            pass
    else:
        print(list(remaining([1, 2, 3])))

class A:
    def go(self):
        return remaining([1]).key

class B:
    def go(self):
        return remaining([1]).key

job(sys.argv[1] == "first")
print(B().go(), A().go())
"""


def test_a_default_key_belongs_to_its_place_in_the_file(project):
    project.write("main.py", TWO_LOOPS)
    (project.root / "pyproject.toml").write_text("")
    own_state = {"NOREDO_DIR": None}
    project.run(args=("first",), env=own_state)
    out = project.run(args=("second",), env=own_state).stdout.splitlines()
    assert out == ["[1, 2, 3]", "main:go#2 main:go"]


@pytest.mark.parametrize("shared", [True, False])
def test_scripts_with_the_same_name_do_not_share_progress(project, tmp_path, shared):
    (project.root / "pyproject.toml").write_text("")
    for folder in ("a", "b"):
        (project.root / folder).mkdir()
        if shared:
            (project.root / folder / "setup.py").write_text("")
        project.write(f"{folder}/run.py", "from noredo import remaining\nprint(list(remaining([1, 2])))\n")
    env = {"NOREDO_DIR": str(tmp_path / "everything") if shared else None}
    assert project.run("a/run.py", env=env).stdout.strip() == "[1, 2]"
    assert project.run("b/run.py", env=env).stdout.strip() == "[1, 2]"
    assert project.run("b/run.py", env=env).stdout.strip() == "[]"


def test_progress_under_an_old_default_key_is_continued(project):
    (project.root / "pyproject.toml").write_text("")
    (project.root / "jobs").mkdir()
    project.write("jobs/run.py", "from noredo import remaining\nprint(list(remaining([1, 2])))\n")
    project.write(
        "earlier.py",
        """
        from noredo import _store, remaining
        list(remaining([1], key="run:<module>"))
        _store.connect().execute("INSERT INTO legacy_jobs VALUES ('run:<module>')")
        """,
    )
    env = {"NOREDO_DIR": None}
    project.run("earlier.py", env=env)
    proc = project.run("jobs/run.py", env=env)
    assert proc.stdout.strip() == "[2]"
    assert "continuing 'run:<module>'" in proc.stderr


def test_an_unnamed_loop_typed_interactively_asks_for_a_name():
    proc = subprocess.run(
        [sys.executable, "-c", "from noredo import remaining\nprint(remaining([1]).key)"],
        env={**os.environ, "PYTHONPATH": SRC},
        capture_output=True,
        text=True,
    )
    assert proc.stdout.startswith("interactive-")
    assert "has no name" in proc.stderr
