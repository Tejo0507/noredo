from __future__ import annotations

import inspect
import queue
import sqlite3
import sys
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from . import _store

if TYPE_CHECKING:
    import asyncio

T = TypeVar("T")

_TICK = 0.2


class NotRun(TypeError):
    pass


@dataclass(frozen=True)
class Options:
    workers: int = 1
    retries: int = 0
    delay: float = 1.0
    errors: str = "raise"

    def __post_init__(self) -> None:
        if self.errors not in ("raise", "skip"):
            raise ValueError('errors must be "raise" or "skip"')
        if not isinstance(self.workers, int) or isinstance(self.workers, bool) or self.workers < 1:
            raise ValueError("workers must be a whole number of at least 1")
        if not isinstance(self.retries, int) or isinstance(self.retries, bool) or self.retries < 0:
            raise ValueError("retries must be a whole number of at least 0")
        if self.delay < 0:
            raise ValueError("delay can't be negative")


@dataclass
class Task(Generic[T]):
    fingerprint: str
    item: T


@dataclass
class Outcome(Generic[T]):
    task: Task[T]
    value: Any = None
    error: Exception | None = None
    fatal: BaseException | None = None


def label(item: Any) -> str:
    try:
        text = repr(item)
    except Exception:
        text = f"<{type(item).__qualname__}>"
    return text if len(text) <= 200 else text[:197] + "..."


def _error_text(exc: BaseException) -> str:
    try:
        text = f"{type(exc).__name__}: {exc}"
    except Exception:
        text = type(exc).__name__
    return text if len(text) <= 2000 else text[:1997] + "..."


class Recorder:
    def __init__(self, root: Path, key: str) -> None:
        self.root = root
        self.key = key
        self.lock = threading.Lock()

    def done(self, task: Task[Any]) -> None:
        self._mark(task, "done", None)

    def failed(self, task: Task[Any], exc: BaseException) -> None:
        self._mark(task, "failed", _error_text(exc))

    def _mark(self, task: Task[Any], status: str, error: str | None) -> None:
        try:
            with self.lock:
                _store.mark(_store.connect_at(self.root), self.key, task.fingerprint, status, error, label(task.item))
        except (sqlite3.Error, OSError) as exc:
            _store.warn_once(
                "mark",
                f"couldn't save progress for {self.key!r} ({exc}). The loop keeps going, but a rerun may "
                "repeat items finished from now on.",
            )


class Runner(Generic[T]):
    def __init__(self, fn: Callable[[T], Any], recorder: Recorder, options: Options, *, quiet: bool = False) -> None:
        self.fn = fn
        self.recorder = recorder
        self.options = options
        self.quiet = quiet
        self.stopping = threading.Event()
        self.running: set[int] = set()

    def outcomes(self, tasks: Iterator[Task[T]]) -> Generator[Outcome[T], None, None]:
        return self._one_by_one(tasks) if self.options.workers == 1 else self._in_parallel(tasks)

    def _one_by_one(self, tasks: Iterator[Task[T]]) -> Generator[Outcome[T], None, None]:
        for task in tasks:
            try:
                value = self._call(task.item)
            except NotRun:
                raise
            except Exception as exc:
                self.recorder.failed(task, exc)
                yield Outcome(task, error=exc)
                if self.options.errors == "raise":
                    raise
            else:
                self.recorder.done(task)
                yield Outcome(task, value)

    def _in_parallel(self, tasks: Iterator[Task[T]]) -> Generator[Outcome[T], None, None]:
        from concurrent.futures import ThreadPoolExecutor

        ready: queue.SimpleQueue[Outcome[T]] = queue.SimpleQueue()
        first_error: Exception | None = None
        waiting = 0
        exhausted = False
        executor = ThreadPoolExecutor(self.options.workers, thread_name_prefix="noredo")
        try:
            while True:
                while not exhausted and first_error is None and waiting < self.options.workers * 2:
                    try:
                        task = next(tasks)
                    except StopIteration:
                        exhausted = True
                        break
                    except Exception as exc:
                        first_error = exc
                        break
                    executor.submit(self._work, task, ready)
                    waiting += 1
                if not waiting:
                    break
                outcome = _next(ready)
                waiting -= 1
                if outcome.fatal is not None:
                    raise outcome.fatal
                if outcome.error is not None and self.options.errors == "raise" and first_error is None:
                    first_error = outcome.error
                yield outcome
        except BaseException as exc:
            self.stopping.set()
            executor.shutdown(wait=False, cancel_futures=True)
            self._wait_for_running(asked=isinstance(exc, KeyboardInterrupt))
            raise
        executor.shutdown(wait=True)
        if first_error is not None:
            raise first_error

    def _work(self, task: Task[T], ready: queue.SimpleQueue[Outcome[T]]) -> None:
        self.running.add(id(task))
        try:
            if not self.stopping.is_set():
                ready.put(self._finished(task))
        finally:
            self.running.discard(id(task))

    def _finished(self, task: Task[T]) -> Outcome[T]:
        try:
            value = self._call(task.item)
        except NotRun as exc:
            return Outcome(task, fatal=exc)
        except Exception as exc:
            self.recorder.failed(task, exc)
            return Outcome(task, error=exc)
        except BaseException as exc:
            return Outcome(task, fatal=exc)
        self.recorder.done(task)
        return Outcome(task, value)

    def _wait_for_running(self, *, asked: bool) -> None:
        if asked and self.running and not self.quiet:
            print(
                f"noredo: finishing {len(self.running)} items already running, press Ctrl+C again to stop now",
                file=sys.stderr,
            )
        while self.running:
            time.sleep(0.02)

    def _call(self, item: T) -> Any:
        return call_with_retries(self.fn, item, self.options, self._pause)

    def _pause(self, seconds: float) -> bool:
        return not self.stopping.wait(seconds)

    async def async_outcomes(self, tasks: AsyncIterator[Task[T]]) -> AsyncGenerator[Outcome[T], None]:
        import asyncio

        ready: asyncio.Queue[Outcome[T]] = asyncio.Queue()
        running: set[asyncio.Task[None]] = set()
        first_error: Exception | None = None
        waiting = 0
        exhausted = False
        try:
            while True:
                while not exhausted and first_error is None and waiting < self.options.workers:
                    try:
                        task = await anext(tasks)
                    except StopAsyncIteration:
                        exhausted = True
                        break
                    except Exception as exc:
                        first_error = exc
                        break
                    job = asyncio.ensure_future(self._async_one(task, ready))
                    running.add(job)
                    waiting += 1
                    job.add_done_callback(running.discard)
                if not waiting:
                    break
                outcome = await ready.get()
                waiting -= 1
                if outcome.fatal is not None:
                    raise outcome.fatal
                if outcome.error is not None and self.options.errors == "raise" and first_error is None:
                    first_error = outcome.error
                yield outcome
        finally:
            left = list(running)
            for job in left:
                job.cancel()
            if left:
                await asyncio.gather(*left, return_exceptions=True)
        if first_error is not None:
            raise first_error

    async def _async_one(self, task: Task[T], ready: asyncio.Queue[Outcome[T]]) -> None:
        try:
            value = await self._async_call(task.item)
        except NotRun as exc:
            ready.put_nowait(Outcome(task, fatal=exc))
        except Exception as exc:
            self.recorder.failed(task, exc)
            ready.put_nowait(Outcome(task, error=exc))
        except BaseException as exc:
            ready.put_nowait(Outcome(task, fatal=exc))
            raise
        else:
            self.recorder.done(task)
            ready.put_nowait(Outcome(task, value))

    async def _async_call(self, item: T) -> Any:
        import asyncio

        direct = inspect.iscoroutinefunction(self.fn)
        wait_for = self.options.delay
        for attempt in range(self.options.retries + 1):
            try:
                result = self.fn(item) if direct else await asyncio.to_thread(self.fn, item)
                return checked(await result if inspect.isawaitable(result) else result)
            except NotRun:
                raise
            except Exception:
                if attempt == self.options.retries:
                    raise
                await asyncio.sleep(wait_for)
                wait_for *= 2
        return None


def call_with_retries(fn: Callable[[Any], Any], item: Any, options: Options, pause: Callable[[float], bool]) -> Any:
    wait_for = options.delay
    for attempt in range(options.retries + 1):
        try:
            return checked(fn(item))
        except NotRun:
            raise
        except Exception:
            if attempt == options.retries or not pause(wait_for):
                raise
            wait_for *= 2
    return None


def checked(result: Any) -> Any:
    if inspect.iscoroutine(result):
        result.close()
        raise NotRun(
            "the function returned a coroutine that was never awaited, so nothing ran. "
            "Pass the async function itself, or use arun()"
        )
    if inspect.isgenerator(result) or inspect.isasyncgen(result):
        raise NotRun("the function is a generator (it uses yield), so calling it runs nothing. Use return instead")
    return result


def _next(ready: queue.SimpleQueue[Outcome[T]]) -> Outcome[T]:
    while True:
        try:
            return ready.get(timeout=_TICK)
        except queue.Empty:
            continue
