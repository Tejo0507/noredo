from __future__ import annotations

import inspect
import os
import sys
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable, Generator, Iterable
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar, cast, overload

from . import _keys, _store
from ._runner import MISSING, ErrorTypes, Options, Outcome, Recorder, Runner, Task, label
from ._values import UnhashableArgument, value_hash

T = TypeVar("T")
R = TypeVar("R")


def _quiet(flag: bool) -> bool:
    return flag or os.environ.get("NOREDO_QUIET", "").strip().lower() in ("1", "true", "yes")


def _is_shard(shard: Any) -> bool:
    return (
        isinstance(shard, (tuple, list))
        and len(shard) == 2
        and all(isinstance(part, int) and not isinstance(part, bool) for part in shard)
        and 0 <= shard[0] < shard[1]
    )


@dataclass
class RunReport:
    key: str
    done: int = 0
    skipped: int = 0
    failed: list[tuple[Any, BaseException]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed

    def __str__(self) -> str:
        return f"{self.key}: {self.done:,} done, {self.skipped:,} skipped, {len(self.failed):,} failed"

    def _add(self, outcome: Outcome[Any]) -> None:
        if outcome.error is None:
            self.done += 1
        else:
            self.failed.append((outcome.task.item, outcome.error))


class _Scan(Generic[T]):
    def __init__(self, owner: remaining[T], *, with_results: bool = False) -> None:
        self.owner = owner
        self.done = owner._saved_set() if with_results else owner._done_set()
        self.legacy = bool(self.done) and not with_results and owner._is_legacy()
        self.known = owner._fingerprints or []
        owner._fingerprints = None
        self.index = 0
        self.skipped = 0
        self.announced = False

    def identify(self, item: T) -> Task[T] | None:
        index = self.index
        self.index += 1
        same = index < len(self.known) and self.known[index][0] is item
        fp = self.known[index][1] if same else self.owner._fp(item)
        return Task(fp, item) if self.owner._is_mine(fp) else None

    def check(self, item: T) -> Task[T] | None:
        task = self.identify(item)
        if task is None:
            return None
        if task.fingerprint in self.done or (self.legacy and self.owner._fp(item, legacy=True) in self.done):
            self.skipped += 1
            return None
        self.starting()
        return task

    def claim(self, item: T) -> Task[T] | None:
        task = self.check(item)
        if task is not None:
            self.done.add(task.fingerprint)
        return task

    def starting(self) -> None:
        if not self.announced:
            self.announced = True
            if self.skipped:
                self.say(f"noredo: resuming {self.owner.key!r}, skipped {self.skipped:,} finished items")

    def say(self, message: str) -> None:
        if not self.owner.quiet:
            print(message, file=sys.stderr)

    def finish(self) -> None:
        if not self.announced and self.skipped:
            self.say(f"noredo: {self.owner.key!r} is already finished ({self.skipped:,} items)")
        self.owner.skipped = self.skipped
        self.owner._done = None


@dataclass
class _Slot(Task[T]):
    outcome: Outcome[T] | None = None
    repeated: bool = False


class _Line(Generic[T]):
    def __init__(self, scan: _Scan[T], recorder: Recorder, options: Options, report: RunReport) -> None:
        self.scan = scan
        self.recorder = recorder
        self.report = report
        self.skip_errors = options.errors == "skip"
        self.limit = options.workers * 2
        self.slots: deque[_Slot[T]] = deque()
        self.seen: set[str] = set()
        self.failed: set[str] = set()
        self.unsaved: dict[str, Any] = {}

    def is_full(self) -> bool:
        return len(self.slots) >= self.limit

    def add(self, item: T) -> _Slot[T] | None:
        task = self.scan.identify(item)
        if task is None:
            return None
        slot = _Slot(task.fingerprint, item)
        self.slots.append(slot)
        if slot.fingerprint in self.seen:
            slot.repeated = True
            return None
        self.seen.add(slot.fingerprint)
        if slot.fingerprint in self.scan.done:
            value = self.recorder.result(slot.fingerprint)
            if value is not MISSING:
                slot.outcome = Outcome(slot, value)
                self.scan.skipped += 1
                return None
        self.scan.starting()
        return slot

    def settle(self, outcome: Outcome[T] | None) -> None:
        if outcome is None:
            return
        cast("_Slot[T]", outcome.task).outcome = outcome
        self.report._add(outcome)
        if outcome.error is not None:
            self.failed.add(outcome.task.fingerprint)
        elif not outcome.saved:
            self.unsaved[outcome.task.fingerprint] = outcome.value

    def ready(self) -> Generator[tuple[T, Any], None, None]:
        while self.slots:
            slot = self.slots[0]
            if slot.repeated:
                self.slots.popleft()
                if slot.fingerprint not in self.failed:
                    yield slot.item, self._again(slot)
                continue
            if slot.outcome is None or (slot.outcome.error is not None and not self.skip_errors):
                return
            self.slots.popleft()
            if slot.outcome.error is None:
                yield slot.item, slot.outcome.value

    def _again(self, slot: _Slot[T]) -> Any:
        if slot.fingerprint in self.unsaved:
            return self.unsaved[slot.fingerprint]
        value = self.recorder.result(slot.fingerprint)
        if value is MISSING:
            raise LookupError(f"the saved result for {label(slot.item)} was removed while map() was running")
        return value


class remaining(Generic[T]):
    def __init__(
        self,
        items: Iterable[T] | AsyncIterable[T],
        key: str | None = None,
        *,
        id: Callable[[T], Any] | None = None,
        shard: tuple[int, int] | None = None,
        dir: str | os.PathLike[str] | None = None,
        quiet: bool = False,
    ) -> None:
        if not isinstance(items, (Iterable, AsyncIterable)):
            raise TypeError(f"remaining() needs something to loop over, not {type(items).__name__}")
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise ValueError("key must be a non-empty string")
        if shard is not None and not _is_shard(shard):
            raise ValueError("shard must be (index, count) with 0 <= index < count, such as (0, 4) to (3, 4)")
        self.items = items
        self.id = id
        self.shard = shard
        self.dir = dir
        self.quiet = _quiet(quiet)
        self.skipped = 0
        self.report: RunReport | None = None
        self._location = _store.Location(dir)
        self._fingerprints: list[tuple[T, str]] | None = None
        self._done: set[str] | None = None
        self.key = key or self._default_key(*_keys.default_key(sys._getframe(1), self._location.path()))

    def _default_key(self, key: str, earlier: str) -> str:
        if earlier in ("", key) or not self._is_legacy(earlier):
            return key
        if not self.quiet:
            print(
                f"noredo: continuing {earlier!r}, saved by an earlier version. New loops here are named {key!r}; "
                "pass key=... to choose a name",
                file=sys.stderr,
            )
        return earlier

    def _fp(self, item: T, *, legacy: bool = False) -> str:
        try:
            return value_hash(self.id(item) if self.id is not None else item, legacy=legacy)[:32]
        except UnhashableArgument as exc:
            raise UnhashableArgument(
                f"remaining({self.key!r}): {exc}. Say what identifies each item with id=, "
                "for example id=lambda item: item.url"
            ) from None

    def _is_mine(self, fp: str) -> bool:
        return self.shard is None or int(fp[:15], 16) % self.shard[1] == self.shard[0]

    def _done_set(self) -> set[str]:
        if self._done is None:
            self._done = _store.query(self._location.path(), lambda conn: _store.done_items(conn, self.key))
        return self._done

    def _saved_set(self) -> set[str]:
        return _store.query(self._location.path(), lambda conn: _store.saved_items(conn, self.key))

    def _is_legacy(self, key: str | None = None) -> bool:
        return _store.query(self._location.path(), lambda conn: _store.is_legacy(conn, key or self.key))

    def _recorder(self, *, keep_results: bool = False) -> Recorder:
        return Recorder(self._location.path(), self.key, keep_results=keep_results)

    def _sync_items(self) -> Iterable[T]:
        if isinstance(self.items, Iterable):
            return self.items
        raise TypeError("this remaining() wraps an async iterable; loop over it with `async for`")

    def __len__(self) -> int:
        items = self.items
        if not hasattr(items, "__len__") or not isinstance(items, Iterable) or iter(items) is items:
            raise TypeError("len() needs items with a length, such as a list")
        if self._fingerprints is None:
            self._fingerprints = [(item, self._fp(item)) for item in items]
        done = self._done_set()
        left = {fp: item for item, fp in self._fingerprints if fp not in done and self._is_mine(fp)}
        if left and done and self._is_legacy():
            return sum(self._fp(item, legacy=True) not in done for item in left.values())
        return len(left)

    def __iter__(self) -> Generator[T, None, None]:
        items = self._sync_items()
        scan, recorder = _Scan(self), self._recorder()
        try:
            for item in items:
                task = scan.check(item)
                if task is not None:
                    yield item
                    recorder.done(task)
                    scan.done.add(task.fingerprint)
        finally:
            scan.finish()

    async def __aiter__(self) -> AsyncGenerator[T, None]:
        scan, recorder = _Scan(self), self._recorder()
        try:
            async for item in self._async_items():
                task = scan.check(item)
                if task is not None:
                    yield item
                    recorder.done(task)
                    scan.done.add(task.fingerprint)
        finally:
            scan.finish()

    async def _async_items(self) -> AsyncGenerator[T, None]:
        if isinstance(self.items, AsyncIterable):
            async for item in self.items:
                yield item
        else:
            for item in self.items:
                yield item

    def run(
        self,
        fn: Callable[[T], Any],
        *,
        workers: int = 1,
        retries: int = 0,
        delay: float = 1.0,
        errors: str = "raise",
        retry_on: ErrorTypes = Exception,
        rate: float | str | None = None,
        processes: bool = False,
    ) -> RunReport:
        options = Options(workers, retries, delay, errors, retry_on, rate, processes)
        if inspect.iscoroutinefunction(fn):
            return self._run_async(fn, options)
        report = self.report = RunReport(self.key)
        runner = Runner(fn, self._recorder(), options, quiet=self.quiet)
        items = self._sync_items()
        scan = _Scan(self)
        try:
            for outcome in runner.outcomes(task for item in items if (task := scan.claim(item)) is not None):
                if outcome is not None:
                    report._add(outcome)
        finally:
            scan.finish()
            report.skipped = scan.skipped
        return report

    def _run_async(self, fn: Callable[[T], Any], options: Options) -> RunReport:
        import asyncio

        if options.processes:
            raise ValueError("processes=True needs a plain function, not an async one")
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._arun(fn, options))
        raise RuntimeError("run() can't start an event loop inside one; use `await remaining(...).arun(fn)`")

    async def arun(
        self,
        fn: Callable[[T], Any],
        *,
        workers: int = 1,
        retries: int = 0,
        delay: float = 1.0,
        errors: str = "raise",
        retry_on: ErrorTypes = Exception,
        rate: float | str | None = None,
    ) -> RunReport:
        return await self._arun(fn, Options(workers, retries, delay, errors, retry_on, rate))

    async def _arun(self, fn: Callable[[T], Any], options: Options) -> RunReport:
        report = self.report = RunReport(self.key)
        runner = Runner(fn, self._recorder(), options, quiet=self.quiet)
        scan = _Scan(self)
        tasks = self._async_tasks(scan)
        outcomes = runner.async_outcomes(tasks)
        try:
            async for outcome in outcomes:
                if outcome is not None:
                    report._add(outcome)
        finally:
            await outcomes.aclose()
            await tasks.aclose()
            scan.finish()
            report.skipped = scan.skipped
        return report

    async def _async_tasks(self, scan: _Scan[T]) -> AsyncGenerator[Task[T], None]:
        async for item in self._async_items():
            task = scan.claim(item)
            if task is not None:
                yield task

    def map(
        self,
        fn: Callable[[T], R],
        *,
        workers: int = 1,
        retries: int = 0,
        delay: float = 1.0,
        errors: str = "raise",
        retry_on: ErrorTypes = Exception,
        rate: float | str | None = None,
        processes: bool = False,
    ) -> Generator[tuple[T, R], None, None]:
        options = Options(workers, retries, delay, errors, retry_on, rate, processes)
        if inspect.iscoroutinefunction(fn):
            raise TypeError("map() needs a plain function; use `async for item, result in remaining(...).amap(fn)`")
        return self._map(fn, options, self._sync_items())

    def _map(self, fn: Callable[[T], R], options: Options, items: Iterable[T]) -> Generator[tuple[T, R], None, None]:
        report = self.report = RunReport(self.key)
        recorder = self._recorder(keep_results=True)
        scan = _Scan(self, with_results=True)
        line = _Line(scan, recorder, options, report)
        outcomes = Runner(fn, recorder, options, quiet=self.quiet).outcomes(_line_up(line, items))
        try:
            for outcome in outcomes:
                line.settle(outcome)
                yield from line.ready()
            yield from line.ready()
        except Exception:
            yield from line.ready()
            raise
        finally:
            outcomes.close()
            scan.finish()
            report.skipped = scan.skipped

    @overload
    def amap(
        self,
        fn: Callable[[T], Awaitable[R]],
        *,
        workers: int = ...,
        retries: int = ...,
        delay: float = ...,
        errors: str = ...,
        retry_on: ErrorTypes = ...,
        rate: float | str | None = ...,
    ) -> AsyncGenerator[tuple[T, R], None]: ...

    @overload
    def amap(
        self,
        fn: Callable[[T], R],
        *,
        workers: int = ...,
        retries: int = ...,
        delay: float = ...,
        errors: str = ...,
        retry_on: ErrorTypes = ...,
        rate: float | str | None = ...,
    ) -> AsyncGenerator[tuple[T, R], None]: ...

    def amap(
        self,
        fn: Callable[[T], Any],
        *,
        workers: int = 1,
        retries: int = 0,
        delay: float = 1.0,
        errors: str = "raise",
        retry_on: ErrorTypes = Exception,
        rate: float | str | None = None,
    ) -> AsyncGenerator[tuple[T, Any], None]:
        return self._amap(fn, Options(workers, retries, delay, errors, retry_on, rate))

    async def _amap(self, fn: Callable[[T], Any], options: Options) -> AsyncGenerator[tuple[T, Any], None]:
        report = self.report = RunReport(self.key)
        recorder = self._recorder(keep_results=True)
        scan = _Scan(self, with_results=True)
        line = _Line(scan, recorder, options, report)
        tasks = self._async_line_up(line)
        outcomes = Runner(fn, recorder, options, quiet=self.quiet).async_outcomes(tasks)
        try:
            async for outcome in outcomes:
                line.settle(outcome)
                for pair in line.ready():
                    yield pair
            for pair in line.ready():
                yield pair
        except Exception:
            for pair in line.ready():
                yield pair
            raise
        finally:
            await outcomes.aclose()
            await tasks.aclose()
            scan.finish()
            report.skipped = scan.skipped

    async def _async_line_up(self, line: _Line[T]) -> AsyncGenerator[Task[T] | None, None]:
        async for item in self._async_items():
            while line.is_full():
                yield None
            slot = line.add(item)
            if slot is not None:
                yield slot

    def __repr__(self) -> str:
        return f"remaining(key={self.key!r})"


def _line_up(line: _Line[T], items: Iterable[T]) -> Generator[Task[T] | None, None, None]:
    for item in items:
        while line.is_full():
            yield None
        slot = line.add(item)
        if slot is not None:
            yield slot
