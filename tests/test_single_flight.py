from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from noredo import CacheInfo, freshcache


def together(count, fn):
    barrier = threading.Barrier(count)

    def go(n):
        barrier.wait(10)
        return fn(n)

    with ThreadPoolExecutor(count) as pool:
        futures = [pool.submit(go, n) for n in range(count)]
        return [future.exception() or future.result() for future in futures]


def test_threads_asking_for_the_same_thing_compute_it_once():
    calls = []

    @freshcache
    def slow(x):
        calls.append(x)
        time.sleep(0.1)
        return x * 2

    assert together(8, lambda n: slow(21)) == [42] * 8
    assert calls == [21]
    assert (slow.cache_info().hits, slow.cache_info().misses) == (7, 1)


def test_different_arguments_do_not_wait_for_each_other():
    meeting = threading.Barrier(4)

    @freshcache
    def slow(x):
        meeting.wait(10)
        return x

    assert together(4, slow) == [0, 1, 2, 3]


def test_a_failure_is_not_shared_with_the_threads_that_waited():
    calls = []

    @freshcache
    def flaky(x):
        calls.append(x)
        time.sleep(0.05)
        if len(calls) == 1:
            raise ValueError("first")
        return "ok"

    results = together(4, lambda n: flaky(1))
    assert sorted(str(result) for result in results) == ["first", "ok", "ok", "ok"]


def test_results_that_cannot_be_saved_are_computed_by_everyone():
    @freshcache
    def unsavable(x):
        time.sleep(0.05)
        return threading.Lock()

    with pytest.warns(UserWarning, match="can't be saved"):
        results = together(3, lambda n: unsavable(1))
    assert len({id(result) for result in results}) == 3


def test_a_function_that_calls_itself_with_the_same_arguments_does_not_hang():
    depth = []

    @freshcache
    def again(x):
        depth.append(x)
        return again(x) if len(depth) < 3 else "done"

    assert again(1) == "done"
    assert len(depth) == 3


def test_recursion_with_smaller_arguments_still_works():
    @freshcache
    def fib(n):
        return n if n < 2 else fib(n - 1) + fib(n - 2)

    assert fib(30) == 832040
    assert fib.cache_info().misses == 31


def test_coroutines_asking_for_the_same_thing_compute_it_once():
    calls = []

    @freshcache
    async def slow(x):
        calls.append(x)
        await asyncio.sleep(0.05)
        return x * 2

    async def everyone():
        return await asyncio.gather(*(slow(21) for _ in range(50)))

    assert asyncio.run(everyone()) == [42] * 50
    assert calls == [21]
    assert (slow.cache_info().hits, slow.cache_info().misses) == (49, 1)


def test_cancelling_the_first_coroutine_does_not_strand_the_others():
    calls = []

    @freshcache
    async def slow(x):
        calls.append(x)
        await asyncio.sleep(0.05)
        return x

    async def scenario():
        first = asyncio.create_task(slow(1))
        await asyncio.sleep(0.01)
        rest = [asyncio.create_task(slow(1)) for _ in range(3)]
        await asyncio.sleep(0.01)
        first.cancel()
        rest[0].cancel()
        return await asyncio.wait_for(asyncio.gather(*rest, return_exceptions=True), 5)

    results = asyncio.run(scenario())
    assert isinstance(results[0], asyncio.CancelledError)
    assert results[1:] == [1, 1]


def test_event_loops_in_different_threads_do_not_share_waiting():
    @freshcache
    async def slow(x):
        await asyncio.sleep(0.05)
        return x

    assert together(4, lambda n: asyncio.run(slow(7))) == [7] * 4


def test_cache_info_counts_results_for_the_current_code(tmp_path):
    @freshcache
    def work(x):
        return "x" * x

    assert work.cache_info() == CacheInfo(hits=0, misses=0, results=0, bytes=0)
    assert not (tmp_path / "state").exists()
    work(1)
    work(2)
    work(2)
    info = work.cache_info()
    assert (info.hits, info.misses, info.results) == (1, 2, 2)
    assert info.bytes > 0
    work.cache_clear()
    assert work.cache_info().results == 0


def test_calls_while_disabled_are_not_counted(monkeypatch):
    @freshcache
    def work(x):
        return x

    monkeypatch.setenv("NOREDO_DISABLE", "1")
    work(1)
    monkeypatch.delenv("NOREDO_DISABLE")
    assert work.cache_info() == CacheInfo(0, 0, 0, 0)
