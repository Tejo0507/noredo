from __future__ import annotations

import asyncio
import os
import random
import threading
import time

import pytest

from noredo import _store, remaining, reset


def saved(job):
    return len(_store.saved_items(_store.connect(), job))


@pytest.mark.parametrize("workers", [1, 4])
def test_pairs_come_back_in_input_order(workers):
    def square(n):
        time.sleep(random.random() * 0.01)
        return n * n

    assert list(remaining(range(30), key="job").map(square, workers=workers)) == [(n, n * n) for n in range(30)]


@pytest.mark.parametrize("workers", [1, 4])
def test_a_rerun_returns_every_result_without_calling_again(workers):
    calls = []

    def work(n):
        calls.append(n)
        return {"n": n}

    first = list(remaining(range(10), key="job").map(work, workers=workers))
    again = remaining(range(12), key="job")
    second = list(again.map(work, workers=workers))
    assert second[:10] == first
    assert sorted(calls) == list(range(12))
    assert (again.report.done, again.report.skipped) == (2, 10)


def test_a_failure_keeps_what_finished_and_the_rerun_continues():
    broken = {3}
    calls = []

    def work(n):
        calls.append(n)
        if n in broken:
            raise ValueError("no")
        return n

    seen = []
    with pytest.raises(ValueError, match="no"):
        for pair in remaining(range(6), key="job").map(work):
            seen.append(pair)
    assert seen == [(0, 0), (1, 1), (2, 2)]
    broken.clear()
    assert list(remaining(range(6), key="job").map(work)) == [(n, n) for n in range(6)]
    assert calls == [0, 1, 2, 3, 3, 4, 5]


def test_parallel_failure_still_hands_over_the_results_before_it():
    def work(n):
        if n == 5:
            time.sleep(0.05)
            raise ValueError("no")
        return n

    seen = []
    with pytest.raises(ValueError):
        for item, _ in remaining(range(40), key="job").map(work, workers=4):
            seen.append(item)
    assert seen == [0, 1, 2, 3, 4]


def test_skipped_errors_are_left_out_and_reported():
    def work(n):
        if n % 3 == 0:
            raise ValueError(n)
        return n

    loop = remaining(range(9), key="job")
    assert [item for item, _ in loop.map(work, workers=3, errors="skip")] == [1, 2, 4, 5, 7, 8]
    assert sorted(item for item, _ in loop.report.failed) == [0, 3, 6]
    assert not loop.report.ok


@pytest.mark.parametrize("workers", [1, 3])
def test_repeated_items_are_computed_once_and_returned_each_time(workers):
    calls = []

    def work(n):
        calls.append(n)
        return n * 10

    items = [1, 2, 1, 1, 3, 2]
    assert list(remaining(items, key="job").map(work, workers=workers)) == [(n, n * 10) for n in items]
    assert sorted(calls) == [1, 2, 3]


def test_repeats_of_a_failed_item_are_left_out_too():
    def work(n):
        if n == 1:
            raise ValueError
        return n

    assert list(remaining([1, 2, 1, 2], key="job").map(work, errors="skip")) == [(2, 2), (2, 2)]


def test_none_is_a_result_like_any_other():
    calls = []
    assert list(remaining([1, 2], key="job").map(calls.append)) == [(1, None), (2, None)]
    assert list(remaining([1, 2], key="job").map(calls.append)) == [(1, None), (2, None)]
    assert calls == [1, 2]


def test_items_finished_by_run_are_computed_for_map():
    calls = []
    remaining([1, 2], key="job").run(calls.append)
    assert list(remaining([1, 2], key="job").map(lambda n: n)) == [(1, 1), (2, 2)]
    assert list(remaining([1, 2], key="job")) == []


def test_a_result_that_cannot_be_saved_fails_its_item():
    with pytest.raises(TypeError, match="can't save a result of type Lock|can't save a result of type lock"):
        list(remaining([1], key="job").map(lambda n: threading.Lock()))
    assert saved("job") == 0


def test_an_unsavable_result_is_not_retried():
    calls = []

    def work(n):
        calls.append(n)
        return threading.Lock()

    with pytest.raises(TypeError):
        list(remaining([1], key="job").map(work, retries=3, delay=0))
    assert calls == [1]


def test_a_changed_result_is_computed_again():
    calls = []

    def work(n):
        calls.append(n)
        return n

    list(remaining([1, 2], key="job").map(work))
    conn = _store.connect()
    conn.execute("UPDATE results SET value = ? WHERE rowid = (SELECT MIN(rowid) FROM results)", (b"\x80\x04K\x63.",))
    assert list(remaining([1, 2], key="job").map(work)) == [(1, 1), (2, 2)]
    assert len(calls) == 3


def test_a_result_moved_to_another_item_is_not_trusted():
    list(remaining([1, 2], key="job").map(lambda n: n))
    conn = _store.connect()
    value, sig = conn.execute("SELECT value, sig FROM results LIMIT 1").fetchone()
    conn.execute("UPDATE results SET value = ?, sig = ?", (value, sig))
    assert list(remaining([1, 2], key="job").map(lambda n: n)) == [(1, 1), (2, 2)]


@pytest.mark.parametrize("workers", [1, 4])
def test_stopping_early_keeps_what_was_finished(workers):
    calls = []

    def work(n):
        calls.append(n)
        return n

    for item, _ in remaining(range(100), key="job").map(work, workers=workers):
        if item == 4:
            break
    assert 5 <= len(calls) < 100
    assert saved("job") == len(calls)
    assert len(list(remaining(range(100), key="job").map(work, workers=workers))) == 100
    assert len(calls) == 100


def test_items_are_read_only_as_fast_as_results_are_used():
    read = []

    def items():
        for n in range(1000):
            read.append(n)
            yield n

    results = remaining(items(), key="job").map(lambda n: n, workers=2)
    for _ in range(5):
        next(results)
    time.sleep(0.05)
    assert len(read) < 20
    results.close()


def test_one_slow_item_does_not_pile_up_results():
    release = threading.Event()
    started = []

    def work(n):
        started.append(n)
        if n == 0:
            release.wait(5)
        return n

    results = remaining(range(1000), key="job").map(work, workers=2)
    threading.Timer(0.2, release.set).start()
    assert next(results) == (0, 0)
    assert len(started) < 20
    results.close()


def test_reset_deletes_results():
    list(remaining([1], key="job").map(lambda n: "old"))
    reset("job")
    assert saved("job") == 0
    assert list(remaining([1], key="job").map(lambda n: "new")) == [(1, "new")]


def test_map_refuses_an_async_function():
    async def work(n):
        return n

    with pytest.raises(TypeError, match="amap"):
        remaining([1], key="job").map(work)


def test_bad_options_are_reported_before_the_loop_starts():
    with pytest.raises(ValueError, match="workers"):
        remaining([1], key="job").map(str, workers=0)


@pytest.mark.parametrize("workers", [1, 5])
def test_amap_keeps_order_and_resumes(workers):
    calls = []

    async def work(n):
        calls.append(n)
        await asyncio.sleep(random.random() * 0.01)
        return -n

    async def collect(count):
        return [pair async for pair in remaining(range(count), key="job").amap(work, workers=workers)]

    assert asyncio.run(collect(10)) == [(n, -n) for n in range(10)]
    assert asyncio.run(collect(13)) == [(n, -n) for n in range(13)]
    assert sorted(calls) == list(range(13))


def test_amap_takes_a_plain_function_and_an_async_source():
    async def source():
        for n in range(4):
            yield n

    async def collect():
        return [pair async for pair in remaining(source(), key="job").amap(str, workers=2)]

    assert asyncio.run(collect()) == [(n, str(n)) for n in range(4)]


def test_amap_failure_hands_over_the_results_before_it():
    async def work(n):
        await asyncio.sleep(0.001 * n)
        if n == 3:
            raise ValueError
        return n

    seen = []

    async def collect():
        async for item, _ in remaining(range(10), key="job").amap(work, workers=2):
            seen.append(item)

    with pytest.raises(ValueError):
        asyncio.run(collect())
    assert seen == [0, 1, 2]


def test_a_killed_map_continues_where_it_stopped(project):
    project.write(
        "main.py",
        """
        import os, sys
        from noredo import remaining

        def work(n):
            with open("calls.txt", "a") as log:
                log.write(f"{n}\\n")
            return n * n

        total = 0
        for item, square in remaining(range(10)).map(work):
            total += square
            if item == 6 and "--die" in sys.argv:
                os._exit(9)
        print(total)
        """,
    )
    assert project.run(check=False, args=("--die",)).returncode == 9
    assert project.run().stdout.strip() == str(sum(n * n for n in range(10)))
    calls = (project.root / "calls.txt").read_text().split()
    assert sorted(map(int, calls)) == list(range(10))


def test_results_are_signed_with_the_users_key(monkeypatch):
    from noredo import _signing

    list(remaining([1], key="job").map(lambda n: "theirs"))
    monkeypatch.setenv("NOREDO_KEY", "someone else")
    _signing.reset_for_tests()
    assert list(remaining([1], key="job").map(lambda n: "mine")) == [(1, "mine")]
    assert os.environ["NOREDO_KEY"] == "someone else"
