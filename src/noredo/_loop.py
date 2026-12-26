from __future__ import annotations

import asyncio
import inspect
import os
import sqlite3
import sys
import threading
import time
from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable, Generator, Iterable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

from . import _store
from ._values import UnhashableArgument, value_hash

T = TypeVar("T")


_call_sites: dict[tuple[str, str], list[int]] = {}
_call_sites_lock = threading.Lock()


def _default_key(depth: int) -> str:
    frame = sys._getframe(depth + 1)
    code = frame.f_code
    base = f"{Path(code.co_filename).stem}:{code.co_name}"
    with _call_sites_lock:
        sites = _call_sites.setdefault((code.co_filename, code.co_name), [])
        if frame.f_lineno not in sites:
            sites.append(frame.f_lineno)
        position = sites.index(frame.f_lineno)
    return base if position == 0 else f"{base}#{position + 1}"


def _quiet(flag: bool) -> bool:
    return flag or os.environ.get("NOREDO_QUIET", "").strip().lower() in ("1", "true", "yes")


def _label(item: Any) -> str:
    try:
        text = repr(item)
    except Exception:
        text = f"<{type(item).__qualname__}>"
    return text if len(text) <= 200 else text[:197] + "..."


def _error_text(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= 2000 else text[:1997] + "..."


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


class _Scan:
    def __init__(self, owner: remaining[Any]) -> None:
        self.owner = owner
        self.done = owner._done_set()
        self.legacy = bool(self.done) and owner._is_legacy()
        self.fps = owner._fingerprints
        owner._fingerprints = None
        self.index = 0
        self.skipped = 0
        self.announced = False

    def check(self, item: Any) -> str | None:
        fps, index = self.fps, self.index
        self.index += 1
        fp = fps[index] if fps is not None and index < len(fps) else self.owner._fp(item)
        if fp in self.done or (self.legacy and self.owner._fp(item, legacy=True) in self.done):
            self.skipped += 1
            return None
        if not self.announced:
            self.announced = True
            if self.skipped and not self.owner.quiet:
                print(
                    f"noredo: resuming {self.owner.key!r}, skipped {self.skipped:,} finished items",
                    file=sys.stderr,
                )
        return fp

    def finish(self) -> None:
        if not self.announced and self.skipped and not self.owner.quiet:
            print(f"noredo: {self.owner.key!r} is already finished ({self.skipped:,} items)", file=sys.stderr)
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
        self.key = key or _default_key(1)
        self.id = id
        self.dir = dir
        self._location = _store.Location(dir)
        self.quiet = _quiet(quiet)
        self._fingerprints: list[str] | None = None
        self._done: set[str] | None = None
        self.skipped = 0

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

    def _is_legacy(self) -> bool:
        return _store.query(self._location.path(), lambda conn: _store.is_legacy(conn, self.key))

    def _mark_done(self, fp: str, item: Any) -> None:
        self._mark(fp, "done", None, item)

    def _mark_failed(self, fp: str, item: Any, exc: BaseException) -> None:
        self._mark(fp, "failed", _error_text(exc), item)

    def _mark(self, fp: str, status: str, error: str | None, item: Any) -> None:
        try:
            _store.mark(_store.connect_at(self._location.path()), self.key, fp, status, error, _label(item))
        except (sqlite3.Error, OSError) as exc:
            _store.warn_once(
                "mark",
                f"couldn't save progress for {self.key!r} ({exc}). The loop keeps going, but a rerun may "
                "repeat items finished from now on.",
            )

    def _sync_items(self) -> Iterable[T]:
        if isinstance(self.items, Iterable):
            return self.items
        raise TypeError("this remaining() wraps an async iterable; loop over it with `async for`")

    def __len__(self) -> int:
        items = self.items
        if not hasattr(items, "__len__") or not isinstance(items, Iterable) or iter(items) is items:
            raise TypeError("len() needs items with a length, such as a list")
        if self._fingerprints is None:
            self._fingerprints = [self._fp(item) for item in items]
        done = self._done_set()
        left = [item for item, fp in zip(items, self._fingerprints, strict=False) if fp not in done]
        if left and done and self._is_legacy():
            left = [item for item in left if self._fp(item, legacy=True) not in done]
        return len(left)

    def __iter__(self) -> Generator[T, None, None]:
        items = self._sync_items()
        scan = _Scan(self)
        try:
            for item in items:
                fp = scan.check(item)
                if fp is None:
                    continue
                yield item
                self._mark_done(fp, item)
                scan.done.add(fp)
        finally:
            scan.finish()

    async def __aiter__(self) -> AsyncGenerator[T, None]:
        scan = _Scan(self)
        try:
            async for fp, item in self._async_pending(scan):
                yield item
                self._mark_done(fp, item)
                scan.done.add(fp)
        finally:
            scan.finish()

    def _pending(self, scan: _Scan) -> Generator[tuple[str, T], None, None]:
        for item in self._sync_items():
            fp = scan.check(item)
            if fp is not None:
                yield fp, item

    def run(
        self,
        fn: Callable[[T], Any],
        *,
        workers: int = 1,
        retries: int = 0,
        delay: float = 1.0,
        errors: str = "raise",
    ) -> RunReport:
        _check_run_options(workers, retries, delay, errors)
        if inspect.iscoroutinefunction(fn):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return asyncio.run(self.arun(fn, workers=workers, retries=retries, delay=delay, errors=errors))
            raise RuntimeError("run() can't start an event loop inside one; use `await remaining(...).arun(fn)`")
        report = RunReport(self.key)
        scan = _Scan(self)
        try:
            if workers == 1:
                self._run_inline(fn, scan, report, retries, delay, errors)
            else:
                self._run_threads(fn, scan, report, workers, retries, delay, errors)
        finally:
            scan.finish()
            report.skipped = scan.skipped
        return report

    def _run_inline(
        self, fn: Callable[[T], Any], scan: _Scan, report: RunReport, retries: int, delay: float, errors: str
    ) -> None:
        for fp, item in self._pending(scan):
            try:
                _call_with_retries(fn, item, retries, delay)
            except Exception as exc:
                self._mark_failed(fp, item, exc)
                report.failed.append((item, exc))
                if errors == "raise":
                    raise
                continue
            self._mark_done(fp, item)
            report.done += 1

    def _run_threads(
        self,
        fn: Callable[[T], Any],
        scan: _Scan,
        report: RunReport,
        workers: int,
        retries: int,
        delay: float,
        errors: str,
    ) -> None:
        pending = self._pending(scan)
        in_flight: dict[Future[Any], tuple[str, T]] = {}
        first_error: BaseException | None = None
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="noredo")
        try:
            exhausted = False
            while True:
                while not exhausted and first_error is None and len(in_flight) < workers * 2:
                    try:
                        fp, item = next(pending)
                    except StopIteration:
                        exhausted = True
                        break
                    in_flight[executor.submit(_call_with_retries, fn, item, retries, delay)] = (fp, item)
                if not in_flight:
                    break
                finished, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for future in finished:
                    fp, item = in_flight.pop(future)
                    exc = future.exception()
                    if exc is None:
                        self._mark_done(fp, item)
                        report.done += 1
                    elif isinstance(exc, Exception):
                        self._mark_failed(fp, item, exc)
                        report.failed.append((item, exc))
                        if errors == "raise" and first_error is None:
                            first_error = exc
                    else:
                        raise exc
        except BaseException:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        executor.shutdown(wait=True)
        if first_error is not None:
            raise first_error

    async def arun(
        self,
        fn: Callable[[T], Any],
        *,
        workers: int = 1,
        retries: int = 0,
        delay: float = 1.0,
        errors: str = "raise",
    ) -> RunReport:
        _check_run_options(workers, retries, delay, errors)
        report = RunReport(self.key)
        scan = _Scan(self)
        in_flight: dict[asyncio.Task[Any], tuple[str, T]] = {}
        first_error: BaseException | None = None
        source = self._async_pending(scan)
        try:
            exhausted = False
            while True:
                while not exhausted and first_error is None and len(in_flight) < workers:
                    try:
                        fp, item = await source.__anext__()
                    except StopAsyncIteration:
                        exhausted = True
                        break
                    task = asyncio.ensure_future(_acall_with_retries(fn, item, retries, delay))
                    in_flight[task] = (fp, item)
                if not in_flight:
                    break
                finished, _ = await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    fp, item = in_flight.pop(task)
                    exc = task.exception()
                    if exc is None:
                        self._mark_done(fp, item)
                        report.done += 1
                    elif isinstance(exc, Exception):
                        self._mark_failed(fp, item, exc)
                        report.failed.append((item, exc))
                        if errors == "raise" and first_error is None:
                            first_error = exc
                    else:
                        raise exc
        except BaseException:
            for task in in_flight:
                task.cancel()
            raise
        finally:
            await source.aclose()
            scan.finish()
            report.skipped = scan.skipped
        if first_error is not None:
            raise first_error
        return report

    async def _async_pending(self, scan: _Scan) -> AsyncGenerator[tuple[str, T], None]:
        if isinstance(self.items, AsyncIterable):
            async for item in self.items:
                fp = scan.check(item)
                if fp is not None:
                    yield fp, item
        else:
            for item in self.items:
                fp = scan.check(item)
                if fp is not None:
                    yield fp, item

    def __repr__(self) -> str:
        return f"remaining(key={self.key!r})"


def _check_run_options(workers: int, retries: int, delay: float, errors: str) -> None:
    if errors not in ("raise", "skip"):
        raise ValueError('errors must be "raise" or "skip"')
    if not isinstance(workers, int) or isinstance(workers, bool) or workers < 1:
        raise ValueError("workers must be a whole number of at least 1")
    if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
        raise ValueError("retries must be a whole number of at least 0")
    if delay < 0:
        raise ValueError("delay can't be negative")


def _call_with_retries(fn: Callable[[Any], Any], item: Any, retries: int, delay: float) -> Any:
    wait_for = delay
    for attempt in range(retries + 1):
        try:
            return fn(item)
        except Exception:
            if attempt == retries:
                raise
            time.sleep(wait_for)
            wait_for *= 2
    return None


async def _acall_with_retries(fn: Callable[[Any], Any], item: Any, retries: int, delay: float) -> Any:
    wait_for = delay
    for attempt in range(retries + 1):
        try:
            if inspect.iscoroutinefunction(fn):
                result: Awaitable[Any] = fn(item)
                return await result
            return await asyncio.to_thread(fn, item)
        except Exception:
            if attempt == retries:
                raise
            await asyncio.sleep(wait_for)
            wait_for *= 2
    return None
