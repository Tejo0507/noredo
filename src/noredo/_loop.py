from __future__ import annotations

import inspect
import os
import sys
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Generator, Iterable
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from . import _keys, _store
from ._runner import Options, Recorder, Runner, Task
from ._values import UnhashableArgument, value_hash

T = TypeVar("T")


def _quiet(flag: bool) -> bool:
    return flag or os.environ.get("NOREDO_QUIET", "").strip().lower() in ("1", "true", "yes")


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


class _Scan(Generic[T]):
    def __init__(self, owner: remaining[T]) -> None:
        self.owner = owner
        self.done = owner._done_set()
        self.legacy = bool(self.done) and owner._is_legacy()
        self.known = owner._fingerprints or []
        owner._fingerprints = None
        self.index = 0
        self.skipped = 0
        self.announced = False

    def check(self, item: T) -> Task[T] | None:
        index = self.index
        self.index += 1
        same = index < len(self.known) and self.known[index][0] is item
        fp = self.known[index][1] if same else self.owner._fp(item)
        if fp in self.done or (self.legacy and self.owner._fp(item, legacy=True) in self.done):
            self.skipped += 1
            return None
        if not self.announced:
            self.announced = True
            if self.skipped:
                self.say(f"noredo: resuming {self.owner.key!r}, skipped {self.skipped:,} finished items")
        return Task(fp, item)

    def claim(self, item: T) -> Task[T] | None:
        task = self.check(item)
        if task is not None:
            self.done.add(task.fingerprint)
        return task

    def say(self, message: str) -> None:
        if not self.owner.quiet:
            print(message, file=sys.stderr)

    def finish(self) -> None:
        if not self.announced and self.skipped:
            self.say(f"noredo: {self.owner.key!r} is already finished ({self.skipped:,} items)")
        self.owner.skipped = self.skipped
        self.owner._done = None


class remaining(Generic[T]):
    def __init__(
        self,
        items: Iterable[T] | AsyncIterable[T],
        key: str | None = None,
        *,
        id: Callable[[T], Any] | None = None,
        dir: str | os.PathLike[str] | None = None,
        quiet: bool = False,
    ) -> None:
        if not isinstance(items, (Iterable, AsyncIterable)):
            raise TypeError(f"remaining() needs something to loop over, not {type(items).__name__}")
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise ValueError("key must be a non-empty string")
        self.items = items
        self.id = id
        self.dir = dir
        self.quiet = _quiet(quiet)
        self.skipped = 0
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

    def _done_set(self) -> set[str]:
        if self._done is None:
            self._done = _store.query(self._location.path(), lambda conn: _store.done_items(conn, self.key))
        return self._done

    def _is_legacy(self, key: str | None = None) -> bool:
        return _store.query(self._location.path(), lambda conn: _store.is_legacy(conn, key or self.key))

    def _recorder(self) -> Recorder:
        return Recorder(self._location.path(), self.key)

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
        left = {fp: item for item, fp in self._fingerprints if fp not in done}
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
    ) -> RunReport:
        options = Options(workers, retries, delay, errors)
        if inspect.iscoroutinefunction(fn):
            return self._run_async(fn, options)
        report = RunReport(self.key)
        runner = Runner(fn, self._recorder(), options, quiet=self.quiet)
        items = self._sync_items()
        scan = _Scan(self)
        try:
            for outcome in runner.outcomes(task for item in items if (task := scan.claim(item)) is not None):
                _add(report, outcome.task.item, outcome.error)
        finally:
            scan.finish()
            report.skipped = scan.skipped
        return report

    def _run_async(self, fn: Callable[[T], Any], options: Options) -> RunReport:
        import asyncio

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
    ) -> RunReport:
        return await self._arun(fn, Options(workers, retries, delay, errors))

    async def _arun(self, fn: Callable[[T], Any], options: Options) -> RunReport:
        report = RunReport(self.key)
        runner = Runner(fn, self._recorder(), options, quiet=self.quiet)
        scan = _Scan(self)
        tasks = self._async_tasks(scan)
        outcomes = runner.async_outcomes(tasks)
        try:
            async for outcome in outcomes:
                _add(report, outcome.task.item, outcome.error)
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

    def __repr__(self) -> str:
        return f"remaining(key={self.key!r})"


def _add(report: RunReport, item: Any, error: Exception | None) -> None:
    if error is None:
        report.done += 1
    else:
        report.failed.append((item, error))
