from __future__ import annotations

import asyncio
import threading
import time

import pytest

from noredo import remaining


async def agen(n):
    for i in range(n):
        await asyncio.sleep(0)
        yield i


def test_async_for_over_an_async_iterable():
    async def main():
        seen = []
        with pytest.raises(RuntimeError):
            async for x in remaining(agen(6), key="a"):
                if x == 3:
                    raise RuntimeError
                seen.append(x)
        rest = [x async for x in remaining(agen(6), key="a", quiet=True)]
        return seen, rest

    assert asyncio.run(main()) == ([0, 1, 2], [3, 4, 5])


def test_async_for_over_a_plain_list():
    async def main():
        return [x async for x in remaining([1, 2, 3], key="b")]

    assert asyncio.run(main()) == [1, 2, 3]
    assert list(remaining([1, 2, 3], key="b")) == []


def test_plain_for_over_an_async_iterable_explains_itself():
    with pytest.raises(TypeError, match="async for"):
        list(remaining(agen(2), key="c"))


def test_threads_run_items_in_parallel_and_record_each():
    active = {"now": 0, "peak": 0}
    lock = threading.Lock()

    def work(x):
        with lock:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
        time.sleep(0.05)
        with lock:
            active["now"] -= 1

    report = remaining(range(20), key="t").run(work, workers=5)
    assert report.done == 20
    assert active["peak"] > 1
    assert list(remaining(range(20), key="t", quiet=True)) == []


def test_threads_skip_failures_and_retry_them_next_run():
    bad = {3, 7}

    def work(x):
        if x in bad:
            raise ValueError(x)

    first = remaining(range(10), key="t", quiet=True).run(work, workers=4, errors="skip")
    assert first.done == 8
    assert sorted(item for item, _ in first.failed) == [3, 7]
    bad.clear()
    second = remaining(range(10), key="t", quiet=True).run(work, workers=4, errors="skip")
    assert second.done == 2
    assert second.skipped == 8


def test_threads_stop_submitting_after_the_first_error_in_raise_mode():
    started = []

    def work(x):
        started.append(x)
        if x == 0:
            raise KeyError("first")
        time.sleep(0.01)

    with pytest.raises(KeyError):
        remaining(range(1000), key="t", quiet=True).run(work, workers=2)
    assert len(started) < 50


def test_generators_are_consumed_lazily_by_workers():
    produced = []

    def source():
        for i in range(10_000):
            produced.append(i)
            yield i

    def work(x):
        if x == 5:
            raise StopProcessing

    class StopProcessing(Exception):
        pass

    with pytest.raises(StopProcessing):
        remaining(source(), key="lazy").run(work, workers=3)
    assert len(produced) < 100


def test_async_functions_run_concurrently():
    active = {"now": 0, "peak": 0}

    async def fetch(x):
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        await asyncio.sleep(0.02)
        active["now"] -= 1

    report = remaining(range(30), key="aio").run(fetch, workers=10)
    assert report.done == 30
    assert active["peak"] == 10


def test_arun_inside_a_running_loop_with_retries():
    attempts = {}

    async def flaky(x):
        attempts[x] = attempts.get(x, 0) + 1
        if attempts[x] < 2:
            raise ConnectionError

    async def main():
        return await remaining(range(4), key="aio").arun(flaky, workers=2, retries=1, delay=0)

    report = asyncio.run(main())
    assert report.done == 4
    assert all(n == 2 for n in attempts.values())


def test_arun_accepts_plain_functions_and_async_iterables():
    seen = []

    async def main():
        return await remaining(agen(5), key="mixed").arun(seen.append, workers=3)

    assert asyncio.run(main()).done == 5
    assert sorted(seen) == [0, 1, 2, 3, 4]


def test_run_with_an_async_function_inside_a_loop_points_to_arun():
    async def fn(x): ...

    async def main():
        remaining([1], key="x").run(fn)

    with pytest.raises(RuntimeError, match="arun"):
        asyncio.run(main())


def test_arun_raise_mode_records_failure_and_raises():
    async def fn(x):
        if x == 2:
            raise ValueError("two")

    async def main():
        await remaining(range(5), key="r").arun(fn)

    with pytest.raises(ValueError, match="two"):
        asyncio.run(main())
    assert list(remaining(range(5), key="r", quiet=True)) == [2, 3, 4]


@pytest.mark.parametrize(
    "options",
    [{"workers": 0}, {"workers": 1.5}, {"workers": True}, {"retries": -1}, {"delay": -1}, {"errors": "ignore"}],
)
def test_run_options_are_validated(options):
    with pytest.raises(ValueError):
        remaining([1], key="v").run(print, **options)


def test_key_must_be_a_real_string():
    with pytest.raises(ValueError):
        remaining([1], key="  ")
    with pytest.raises(TypeError):
        remaining(5, key="x")
