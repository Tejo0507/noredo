from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

from . import _store
from ._fingerprint import value_hash

T = TypeVar("T")


def _default_key(depth: int) -> str:
    frame = sys._getframe(depth + 1)
    stem = Path(frame.f_code.co_filename).stem
    return f"{stem}:{frame.f_code.co_name}"


def _label(item: Any) -> str:
    text = repr(item)
    return text if len(text) <= 200 else text[:197] + "..."


class remaining(Generic[T]):
    def __init__(
        self,
        items: Iterable[T],
        key: str | None = None,
        *,
        id: Callable[[T], Any] | None = None,
        dir: str | os.PathLike[str] | None = None,
        quiet: bool = False,
    ) -> None:
        self.items = items
        self.key = key or _default_key(1)
        self.id = id
        self.dir = dir
        self.quiet = quiet
        self._fingerprints: list[str] | None = None
        self._done: set[str] | None = None
        self._failed_current = False
        self.skipped = 0

    def _fp(self, item: T) -> str:
        return value_hash(self.id(item) if self.id is not None else item)

    def _done_set(self) -> set[str]:
        if self._done is None:
            self._done = _store.done_items(_store.connect(self.dir), self.key)
        return self._done

    def __len__(self) -> int:
        if not hasattr(self.items, "__len__") or iter(self.items) is self.items:
            raise TypeError("len() needs items with a length, such as a list")
        if self._fingerprints is None:
            self._fingerprints = [self._fp(item) for item in self.items]
        done = self._done_set()
        return sum(fp not in done for fp in self._fingerprints)

    def __iter__(self) -> Generator[T, None, None]:
        conn = _store.connect(self.dir)
        done = self._done_set()
        fps = self._fingerprints
        self._fingerprints = None
        skipped = 0
        announced = False
        for index, item in enumerate(self.items):
            fp = fps[index] if fps is not None and index < len(fps) else self._fp(item)
            if fp in done:
                skipped += 1
                continue
            if not announced:
                announced = True
                if skipped and not self.quiet:
                    print(f"noredo: resuming {self.key!r}, skipped {skipped:,} finished items", file=sys.stderr)
            self._failed_current = False
            yield item
            if self._failed_current:
                continue
            _store.mark(conn, self.key, fp, "done", None, _label(item))
            done.add(fp)
        if not announced and skipped and not self.quiet:
            print(f"noredo: {self.key!r} is already finished ({skipped:,} items)", file=sys.stderr)
        self.skipped = skipped
        self._done = None

    def run(
        self,
        fn: Callable[[T], Any],
        *,
        retries: int = 0,
        delay: float = 1.0,
        errors: str = "raise",
    ) -> RunReport:
        if errors not in ("raise", "skip"):
            raise ValueError('errors must be "raise" or "skip"')
        report = RunReport(self.key)
        conn = _store.connect(self.dir)

        def attempt(item: T) -> None:
            wait = delay
            for n in range(retries + 1):
                try:
                    fn(item)
                    return
                except Exception:
                    if n == retries:
                        raise
                    time.sleep(wait)
                    wait *= 2

        iterator = self.__iter__()
        for item in iterator:
            try:
                attempt(item)
            except Exception as exc:
                _store.mark(conn, self.key, self._fp(item), "failed", f"{type(exc).__name__}: {exc}", _label(item))
                report.failed.append((item, exc))
                self._failed_current = True
                if errors == "raise":
                    iterator.close()
                    raise
                continue
            report.done += 1
        report.skipped = self.skipped
        return report

    def __repr__(self) -> str:
        return f"remaining(key={self.key!r})"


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
