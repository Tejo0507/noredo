from __future__ import annotations

import inspect
import math
import pickle
import queue
import sqlite3
import sys
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from . import _duration, _signing, _store

if TYPE_CHECKING:
    import asyncio
    from concurrent.futures import ProcessPoolExecutor

T = TypeVar("T")

ErrorTypes = type[Exception] | tuple[type[Exception], ...]

MISSING: Any = object()
_TICK = 0.2


class NotRun(TypeError):
    pass


class UnsavableResult(TypeError):
    pass


class WorkerDied(RuntimeError):
    pass


class _Stopped(BaseException):
    pass


_FATAL = (NotRun, WorkerDied)


@dataclass(frozen=True)
class Options:
    workers: int = 1
    retries: int = 0
    delay: float = 1.0
    errors: str = "raise"
    retry_on: ErrorTypes = Exception
    rate: float | str | None = None
    processes: bool = False

    def __post_init__(self) -> None:
        if self.errors not in ("raise", "skip"):
            raise ValueError('errors must be "raise" or "skip"')
        if not isinstance(self.workers, int) or isinstance(self.workers, bool) or self.workers < 1:
            raise ValueError("workers must be a whole number of at least 1")
        if not isinstance(self.retries, int) or isinstance(self.retries, bool) or self.retries < 0:
            raise ValueError("retries must be a whole number of at least 0")
        if not 0 <= self.delay < math.inf:
            raise ValueError("delay must be a number of seconds that isn't negative")
        kinds = self.retry_on if isinstance(self.retry_on, tuple) else (self.retry_on,)
        if not all(isinstance(kind, type) and issubclass(kind, Exception) for kind in kinds):
            raise TypeError("retry_on must be an exception class or a tuple of them")
        if self.rate is not None:
            _duration.per_second(self.rate)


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
    saved: bool = True


class Pace:
    def __init__(self, rate: float | str | None) -> None:
        self.gap = 0.0 if rate is None else 1 / _duration.per_second(rate)
        self.free_at = 0.0
        self.lock = threading.Lock()

    def reserve(self) -> float:
        if not self.gap:
            return 0.0
        with self.lock:
            now = time.monotonic()
            start = max(now, self.free_at)
            self.free_at = start + self.gap
            return start - now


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
    def __init__(self, root: Path, key: str, *, keep_results: bool = False) -> None:
        self.root = root
        self.key = key
        self.keep_results = keep_results
        self.lock = threading.Lock()

    def done(self, task: Task[Any], value: Any = None) -> bool:
        result = self._packed(task, value) if self.keep_results else None
        return self._mark(task, "done", None, result)

    def failed(self, task: Task[Any], exc: BaseException) -> None:
        self._mark(task, "failed", _error_text(exc), None)

    def result(self, fingerprint: str) -> Any:
        with self.lock:
            row = _store.result_get(_store.connect_at(self.root), self.key, fingerprint)
        if row is None or not _signing.verify(row[1], "result", self.key, fingerprint, row[0]):
            return MISSING
        try:
            return pickle.loads(row[0])
        except Exception:
            return MISSING

    def _packed(self, task: Task[Any], value: Any) -> tuple[bytes, bytes]:
        data = _pickled(value)
        return data, _signing.sign("result", self.key, task.fingerprint, data)

    def _mark(self, task: Task[Any], status: str, error: str | None, result: tuple[bytes, bytes] | None) -> bool:
        try:
            with self.lock:
                conn = _store.connect_at(self.root)
                _store.mark(conn, self.key, task.fingerprint, status, error, label(task.item), result)
        except (sqlite3.Error, OSError, OverflowError, MemoryError) as exc:
            _store.warn_once(
                "mark",
                f"couldn't save progress for {self.key!r} ({exc}). The loop keeps going, but a rerun may "
                "repeat items finished from now on.",
            )
            return False
        return True


class Runner(Generic[T]):
    def __init__(self, fn: Callable[[T], Any], recorder: Recorder, options: Options, *, quiet: bool = False) -> None:
        self.fn = fn
        self.recorder = recorder
        self.options = options
        self.quiet = quiet
        self.pace = Pace(options.rate)
        self.stopping = threading.Event()
        self.running: set[int] = set()
        self.pool: ProcessPoolExecutor | None = None

    def outcomes(self, tasks: Iterator[Task[T] | None]) -> Generator[Outcome[T] | None, None, None]:
        if self.options.workers == 1 and not self.options.processes:
            return self._one_by_one(tasks)
        return self._in_parallel(tasks)

    def _one_by_one(self, tasks: Iterator[Task[T] | None]) -> Generator[Outcome[T] | None, None, None]:
        for task in tasks:
            if task is None:
                yield None
                continue
            try:
                outcome = self._settled(task, call(self.fn, task.item, self.options, self.pace, _sleep))
            except NotRun:
                raise
            except Exception as exc:
                self.recorder.failed(task, exc)
                outcome = Outcome(task, error=exc)
            yield outcome
            if outcome.error is not None and self.options.errors == "raise":
                raise outcome.error

    def _settled(self, task: Task[T], value: Any) -> Outcome[T]:
        try:
            return Outcome(task, value, saved=self.recorder.done(task, value))
        except UnsavableResult as exc:
            self.recorder.failed(task, exc)
            return Outcome(task, error=exc)

    def _in_parallel(self, tasks: Iterator[Task[T] | None]) -> Generator[Outcome[T] | None, None, None]:
        todo: queue.SimpleQueue[Task[T] | None] = queue.SimpleQueue()
        ready: queue.SimpleQueue[Outcome[T]] = queue.SimpleQueue()
        threads: list[threading.Thread] = []
        first_error: Exception | None = None
        waiting = 0
        exhausted = False
        idle = False
        if self.options.processes:
            self.pool = _process_pool(self.fn, self.options.workers)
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
                    if task is None:
                        break
                    todo.put(task)
                    waiting += 1
                    if len(threads) < min(waiting, self.options.workers):
                        thread = threading.Thread(target=self._worker, args=(todo, ready), daemon=True)
                        threads.append(thread)
                        thread.start()
                if not waiting:
                    if exhausted or first_error is not None:
                        break
                    yield None
                    continue
                outcome = _next(ready)
                waiting -= 1
                if outcome.fatal is not None:
                    raise outcome.fatal
                if outcome.error is not None and self.options.errors == "raise" and first_error is None:
                    first_error = outcome.error
                yield outcome
        except BaseException as exc:
            self.stopping.set()
            self._wait_for_running(asked=isinstance(exc, KeyboardInterrupt))
            idle = True
            raise
        else:
            idle = True
        finally:
            for _ in threads:
                todo.put(None)
            if idle:
                for thread in threads:
                    if thread.is_alive():
                        thread.join()
                if self.pool is not None:
                    self.pool.shutdown()
        if first_error is not None:
            raise first_error

    def _worker(self, todo: queue.SimpleQueue[Task[T] | None], ready: queue.SimpleQueue[Outcome[T]]) -> None:
        while (task := todo.get()) is not None:
            self.running.add(id(task))
            try:
                if not self.stopping.is_set():
                    ready.put(self._finished(task))
            finally:
                self.running.discard(id(task))

    def _finished(self, task: Task[T]) -> Outcome[T]:
        fn = self.fn if self.pool is None else self._in_process
        try:
            try:
                value = call(fn, task.item, self.options, self.pace, self._pause)
            except _FATAL:
                raise
            except Exception as exc:
                self.recorder.failed(task, exc)
                return Outcome(task, error=exc)
            return self._settled(task, value)
        except BaseException as exc:
            return Outcome(task, fatal=exc)

    def _in_process(self, item: T) -> Any:
        from concurrent.futures import BrokenExecutor

        assert self.pool is not None
        try:
            packed = self.pool.submit(_call_in_process, self.fn, item, self.recorder.keep_results).result()
        except BrokenExecutor as exc:
            raise WorkerDied(
                "a worker process died. That happens when the machine runs out of memory, when the function "
                'crashes Python, or when a script that uses processes=True has no `if __name__ == "__main__":` '
                "around its loop. The items that were running aren't finished and run again next time"
            ) from exc
        return None if packed is None else pickle.loads(packed)

    def _wait_for_running(self, *, asked: bool) -> None:
        if asked and self.running and not self.quiet:
            count = len(self.running)
            print(
                f"noredo: finishing {count} item{'s' if count > 1 else ''} already running, "
                "press Ctrl+C again to stop now",
                file=sys.stderr,
            )
        try:
            while self.running:
                time.sleep(0.02)
        except KeyboardInterrupt:
            _terminate(self.pool)
            raise

    def _pause(self, seconds: float) -> bool:
        return not self.stopping.wait(seconds)

    async def async_outcomes(self, tasks: AsyncIterator[Task[T] | None]) -> AsyncGenerator[Outcome[T] | None, None]:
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
                    if task is None:
                        break
                    job = asyncio.ensure_future(self._async_one(task, ready))
                    running.add(job)
                    waiting += 1
                    job.add_done_callback(running.discard)
                if not waiting:
                    if exhausted or first_error is not None:
                        break
                    yield None
                    continue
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
            ready.put_nowait(self._settled(task, value))

    async def _async_call(self, item: T) -> Any:
        import asyncio

        direct = inspect.iscoroutinefunction(self.fn)
        wait_for = self.options.delay
        for attempt in range(self.options.retries + 1):
            turn = self.pace.reserve()
            if turn:
                await asyncio.sleep(turn)
            try:
                result = self.fn(item) if direct else await asyncio.to_thread(self.fn, item)
                return checked(await result if inspect.isawaitable(result) else result)
            except NotRun:
                raise
            except self.options.retry_on:
                if attempt == self.options.retries:
                    raise
            await asyncio.sleep(wait_for)
            wait_for *= 2
        return None


def call(fn: Callable[[Any], Any], item: Any, options: Options, pace: Pace, pause: Callable[[float], bool]) -> Any:
    wait_for = options.delay
    for attempt in range(options.retries + 1):
        turn = pace.reserve()
        if turn and not pause(turn):
            raise _Stopped
        try:
            return checked(fn(item))
        except (*_FATAL, UnsavableResult):
            raise
        except options.retry_on:
            if attempt == options.retries or not pause(wait_for):
                raise
            wait_for *= 2
    return None


def _process_pool(fn: Callable[[Any], Any], workers: int) -> ProcessPoolExecutor:
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor

    try:
        pickle.dumps(fn)
    except Exception as exc:
        raise TypeError(
            "processes=True needs a function other processes can import: define it with `def` at the top level "
            f"of a module, not as a lambda or inside another function ({exc})"
        ) from None
    method: Any = multiprocessing.get_start_method(allow_none=True)
    if method is None and str(multiprocessing.get_all_start_methods()[0]) == "fork":
        method = "forkserver"
    return ProcessPoolExecutor(workers, multiprocessing.get_context(method), _leave_interrupts_to_the_parent)


def _leave_interrupts_to_the_parent() -> None:
    import signal

    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _call_in_process(fn: Callable[[Any], Any], item: Any, keep_result: bool) -> bytes | None:
    try:
        value = checked(fn(item))
    except Exception as exc:
        if _survives_pickling(exc):
            raise
        raise RuntimeError(_error_text(exc)) from None
    return _pickled(value) if keep_result else None


def _survives_pickling(exc: Exception) -> bool:
    try:
        return type(pickle.loads(pickle.dumps(exc))) is type(exc)
    except Exception:
        return False


def _terminate(pool: ProcessPoolExecutor | None) -> None:
    processes: Any = getattr(pool, "_processes", None) or {}
    for process in list(processes.values()):
        process.terminate()


def _pickled(value: Any) -> bytes:
    try:
        return pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as exc:
        raise UnsavableResult(f"map() can't save a result of type {type(value).__qualname__} ({exc})") from exc


def _sleep(seconds: float) -> bool:
    time.sleep(seconds)
    return True


def checked(result: Any) -> Any:
    if inspect.iscoroutine(result):
        result.close()
        raise NotRun(
            "the function returned a coroutine that was never awaited, so nothing ran. "
            "Pass the async function itself, or use arun() or amap()"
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
