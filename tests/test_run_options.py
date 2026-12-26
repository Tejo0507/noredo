from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from noredo import _duration, _store, remaining

SRC = str(Path(__file__).resolve().parents[1] / "src")


class NeedsTwo(Exception):
    def __init__(self, one, two):
        super().__init__(f"{one} and {two}")


def square(n):
    return n * n


def where(n):
    return os.getpid()


def odd_only(n):
    if n % 2 == 0:
        raise ValueError(f"{n} is even")
    return n


def awkward_error(n):
    raise NeedsTwo("this", "that")


def lock_result(n):
    return threading.Lock()


def crash(n):
    if n == 3:
        os._exit(1)
    return n


async def nothing(n):
    return n


def forgot_to_await(n):
    return nothing(n)


def fails_twice(path):
    with open(path, "a") as log:
        log.write("x")
    if Path(path).stat().st_size < 3:
        raise OSError("not yet")
    return "ok"


def finished(job):
    return len(_store.done_items(_store.connect(), job))


def test_processes_return_results_in_order_from_other_processes():
    assert list(remaining(range(12), key="job").map(square, workers=2, processes=True)) == [
        (n, n * n) for n in range(12)
    ]
    pids = {pid for _, pid in remaining(range(8), key="pids").map(where, workers=2, processes=True)}
    assert os.getpid() not in pids


def test_processes_record_each_item_and_resume():
    report = remaining(range(6), key="job").run(odd_only, workers=2, processes=True, errors="skip")
    assert (report.done, len(report.failed)) == (3, 3)
    assert all(isinstance(exc, ValueError) for _, exc in report.failed)
    assert finished("job") == 3
    assert remaining(range(6), key="job").run(square, workers=2, processes=True).skipped == 3


def test_a_result_only_has_to_be_picklable_when_it_is_kept():
    assert remaining([1], key="run").run(lock_result, processes=True).done == 1
    with pytest.raises(TypeError, match="can't save a result"):
        list(remaining([1], key="map").map(lock_result, processes=True))


def test_an_error_that_cannot_travel_between_processes_keeps_its_message():
    with pytest.raises(RuntimeError, match="NeedsTwo: this and that"):
        remaining([1], key="job").run(awkward_error, processes=True)
    assert "NeedsTwo" in _store.failures(_store.connect(), "job")[0][2]


def test_retries_work_across_processes(tmp_path):
    path = str(tmp_path / "log")
    assert remaining([path], key="job").run(fails_twice, processes=True, retries=2, delay=0).ok


def test_processes_refuse_a_function_they_cannot_import():
    with pytest.raises(TypeError, match="top level"):
        remaining([1], key="job").run(lambda n: n, processes=True)
    with pytest.raises(ValueError, match="plain function"):
        remaining([1], key="job").run(nothing, processes=True)
    with pytest.raises(TypeError, match="never awaited"):
        remaining([1], key="job").run(forgot_to_await, processes=True)
    assert finished("job") == 0


def test_a_worker_that_dies_is_explained_and_its_item_is_not_finished():
    with pytest.raises(RuntimeError, match="worker process died"):
        remaining(range(6), key="job").run(crash, processes=True, retries=2, delay=0)
    done = finished("job")
    assert done == 3
    assert remaining(range(6), key="job").run(square, workers=2, processes=True).done == 3


def test_a_script_without_a_main_guard_is_told_about_it(project):
    project.write(
        "main.py",
        """
        import multiprocessing
        from noredo import remaining

        def work(n):
            return n

        multiprocessing.set_start_method("spawn", force=True)
        remaining([1, 2], key="job").run(work, workers=2, processes=True)
        """,
    )
    proc = project.run(check=False)
    assert proc.returncode != 0
    assert 'if __name__ == "__main__":' in proc.stderr


def test_a_rate_spaces_out_calls_across_workers():
    times = []

    def work(n):
        times.append(time.monotonic())

    remaining(range(6), key="job").run(work, workers=6, rate="20/s")
    assert max(times) - min(times) >= 0.24


def test_a_rate_applies_to_async_functions_and_retries():
    times = []

    async def work(n):
        times.append(time.monotonic())
        if len(times) < 4:
            raise OSError

    asyncio.run(remaining([1], key="job").arun(work, rate=20, retries=5, delay=0))
    assert len(times) == 4
    assert times[-1] - times[0] >= 0.14


@pytest.mark.parametrize(
    ("rate", "expected"),
    [(5, 5), (0.5, 0.5), ("10/s", 10), ("600/m", 10), ("3600/h", 1), ("30 per minute", 0.5), ("1.5 / sec", 1.5)],
)
def test_rates_that_can_be_read(rate, expected):
    assert _duration.per_second(rate) == pytest.approx(expected)


@pytest.mark.parametrize("rate", ["fast", "10", "10/year", 0, -1, "0/s", float("nan"), float("inf")])
def test_rates_that_make_no_sense(rate):
    with pytest.raises(ValueError):
        remaining([1], key="job").run(square, rate=rate)


@pytest.mark.parametrize("rate", [True, [1], b"1/s"])
def test_rates_of_the_wrong_type(rate):
    with pytest.raises(TypeError):
        remaining([1], key="job").run(square, rate=rate)


@pytest.mark.parametrize("workers", [1, 2])
def test_only_the_chosen_errors_are_retried(workers):
    calls = []

    def work(n):
        calls.append(n)
        raise (ValueError if n == 1 else OSError)(n)

    remaining([1, 2], key="job").run(
        work, workers=workers, retries=2, delay=0, retry_on=(OSError, TimeoutError), errors="skip"
    )
    assert (calls.count(1), calls.count(2)) == (1, 3)


def test_only_the_chosen_errors_are_retried_by_arun():
    calls = []

    async def work(n):
        calls.append(n)
        raise (ValueError if n == 1 else OSError)(n)

    asyncio.run(remaining([1, 2], key="job").arun(work, retries=2, delay=0, retry_on=OSError, errors="skip"))
    assert (calls.count(1), calls.count(2)) == (1, 3)


@pytest.mark.parametrize("kinds", [KeyboardInterrupt, "OSError", (OSError, 3), OSError()])
def test_retry_on_takes_exception_classes_only(kinds):
    with pytest.raises(TypeError, match="retry_on"):
        remaining([1], key="job").run(square, retry_on=kinds)


def test_shards_cover_every_item_exactly_once():
    items = [f"item {n}" for n in range(200)]
    parts = [list(remaining(items, key="job", shard=(index, 4))) for index in range(4)]
    assert sorted(sum(parts, [])) == sorted(items)
    assert all(20 < len(part) < 80 for part in parts)


def test_len_and_map_count_only_the_shards_items():
    items = range(50)
    loops = [remaining(items, key="job", shard=(index, 3)) for index in range(3)]
    sizes = [len(loop) for loop in loops]
    assert sum(sizes) == 50
    assert [len(list(loop.map(square))) for loop in loops] == sizes
    assert len(remaining(items, key="job")) == 0


def test_items_of_other_shards_are_not_reported_as_skipped():
    loop = remaining(range(50), key="job", shard=(0, 2))
    report = loop.run(square)
    assert report.skipped == 0
    assert report.done < 50


@pytest.mark.parametrize("shard", [(2, 2), (-1, 2), (0, 0), (0.0, 2), (True, 2), (0,), 3, "01"])
def test_shards_that_make_no_sense(shard):
    with pytest.raises(ValueError, match="shard"):
        remaining([1], key="job", shard=shard)


TWICE = """
import _thread, threading, time
from noredo import remaining

def interrupt():
    time.sleep(0.4)
    _thread.interrupt_main()
    time.sleep(0.4)
    _thread.interrupt_main()

threading.Thread(target=interrupt, daemon=True).start()
remaining(range(10), key="job").run(lambda n: time.sleep(20), workers=2)
"""


def test_a_second_ctrl_c_stops_without_waiting():
    began = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-c", TWICE],
        env={**os.environ, "PYTHONPATH": SRC},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert time.monotonic() - began < 15
    assert proc.returncode != 0
    assert "press Ctrl+C again" in proc.stderr
    assert finished("job") == 0
