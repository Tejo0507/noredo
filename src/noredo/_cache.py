from __future__ import annotations

import datetime as dt
import functools
import inspect
import json
import os
import pickle
import sqlite3
import sys
import threading
import time
import warnings
from collections.abc import Callable, Iterable
from typing import Any, Concatenate, NamedTuple, ParamSpec, Protocol, TypeVar, overload

from . import _duration, _signing, _store
from ._code import CodeVersion, code_version
from ._origin import is_interactive, notebook_cell, qualified_name
from ._values import UnhashableArgument, value_hash
from ._why import changes, sealed

P = ParamSpec("P")
Q = ParamSpec("Q")
S = TypeVar("S")
R = TypeVar("R")
R_co = TypeVar("R_co", covariant=True)

_MISS = object()
_TICK = 0.2


class CacheInfo(NamedTuple):
    hits: int
    misses: int
    results: int
    bytes: int


class CachedFunction(Protocol[P, R_co]):
    cache_name: str

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> R_co: ...

    @overload
    def __get__(self, instance: None, owner: Any = None) -> CachedFunction[P, R_co]: ...

    @overload
    def __get__(self: CachedFunction[Concatenate[S, Q], R], instance: S, owner: Any = None) -> Callable[Q, R]: ...

    def uncached(self, *args: P.args, **kwargs: P.kwargs) -> R_co: ...

    def cache_info(self) -> CacheInfo: ...

    def cache_clear(self, *, stale_only: bool = False) -> int: ...

    def cache_key(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str] | None: ...

    def code_version(self) -> str: ...


class _Flight:
    def __init__(self, owner: object, landed: Any) -> None:
        self.owner = owner
        self.landed = landed


def _disabled() -> bool:
    return os.environ.get("NOREDO_DISABLE", "").strip().lower() in ("1", "true", "yes")


def _signature_of(func: Any) -> inspect.Signature | None:
    try:
        return inspect.signature(func)
    except (TypeError, ValueError):
        return None


class _Cache:
    def __init__(
        self,
        func: Callable[..., Any],
        ignore: Iterable[str],
        directory: Any,
        name: str | None,
        depends: Iterable[Any] = (),
        ttl: float | None = None,
    ) -> None:
        if isinstance(ignore, str):
            ignore = (ignore,)
        self.ttl = ttl
        self.func = func
        self.ignore = frozenset(ignore)
        self.depends = tuple(depends)
        self.location = _store.Location(directory)
        self.name = name or qualified_name(func)
        self.sig = _signature_of(func)
        self.wrapper: Any = None
        self.hits = 0
        self.misses = 0
        self._counting = threading.Lock()
        self._flights: dict[tuple[Any, ...], _Flight] = {}
        self._noted = ""
        self._code: CodeVersion | None = None
        self._code_cell: int | None = None
        unknown = self.ignore - set(self.sig.parameters) if self.sig else set()
        if unknown:
            raise ValueError(f"ignore names parameters {self.name} doesn't have: {', '.join(sorted(unknown))}")

    def code_version(self) -> str:
        return self.code().digest

    def code(self) -> CodeVersion:
        if self._code is not None and not is_interactive():
            return self._code
        cell = notebook_cell()
        if self._code is not None and cell is not None and cell == self._code_cell:
            return self._code
        self._code = code_version(self.func, self.depends)
        self._code_cell = cell
        return self._code

    def args_key(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
        if self.sig is not None:
            try:
                bound = self.sig.bind(*args, **kwargs)
            except TypeError:
                return None
            bound.apply_defaults()
            data: Any = {k: v for k, v in bound.arguments.items() if k not in self.ignore}
        else:
            data = (args, kwargs)
        try:
            return value_hash(data, with_code=True)
        except UnhashableArgument as exc:
            raise UnhashableArgument(
                f"@freshcache on {self.name}: {exc}. Leave that argument out of the key with "
                f"@freshcache(ignore=[...]) if it doesn't change the result."
            ) from None

    def key(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> tuple[str, str] | None:
        args_key = self.args_key(args, kwargs)
        if args_key is None:
            return None
        return self.code_version(), args_key

    def note_code(self) -> None:
        code = self.code()
        if code.digest == self._noted:
            return
        self._noted = code.digest
        parts = sealed(code.parts)
        try:
            before = _store.query(
                self.location.path(),
                lambda conn: _store.version_seen(conn, self.name, code.digest, json.dumps(parts)),
            )
        except (sqlite3.Error, OSError):
            return
        if before is not None and "logging" in sys.modules:
            import logging

            logging.getLogger("noredo").info(
                "%s changed, so its results are computed again: %s",
                self.name,
                "; ".join(changes(json.loads(before), parts)),
            )

    def counted(self, value: Any) -> Any:
        with self._counting:
            if value is _MISS:
                self.misses += 1
            else:
                self.hits += 1
        return value

    def take_off(self, key: tuple[Any, ...], flight: _Flight) -> _Flight:
        return self._flights.setdefault((os.getpid(), *key), flight)

    def land(self, key: tuple[Any, ...], flight: _Flight) -> None:
        self._flights.pop((os.getpid(), *key), None)
        flight.landed.set()

    def call(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        key = None if _disabled() else self.key(args, kwargs)
        if key is None:
            return self.func(*args, **kwargs)
        self.note_code()
        value = self.load(key)
        if value is not _MISS:
            return self.counted(value)
        mine = _Flight(threading.get_ident(), threading.Event())
        flight = self.take_off(key, mine)
        try:
            if flight is not mine and flight.owner != mine.owner:
                while not flight.landed.wait(_TICK):
                    continue
            if self.counted(value := self.load(key)) is _MISS:
                value = self.func(*args, **kwargs)
                self.save(key, value)
            return value
        finally:
            if flight is mine:
                self.land(key, mine)

    async def call_async(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        import asyncio

        key = None if _disabled() else self.key(args, kwargs)
        if key is None:
            return await self.func(*args, **kwargs)
        self.note_code()
        value = self.load(key)
        if value is not _MISS:
            return self.counted(value)
        in_loop = (id(asyncio.get_running_loop()), *key)
        mine = _Flight(asyncio.current_task(), asyncio.Event())
        flight = self.take_off(in_loop, mine)
        try:
            if flight is not mine and flight.owner is not mine.owner:
                await flight.landed.wait()
            if self.counted(value := self.load(key)) is _MISS:
                value = await self.func(*args, **kwargs)
                self.save(key, value)
            return value
        finally:
            if flight is mine:
                self.land(in_loop, mine)

    def info(self) -> CacheInfo:
        root, code = self.location.path(), self.code_version()
        saved = (0, 0)
        if _store.exists(root):
            saved = _store.query(root, lambda conn: _store.cache_size(conn, self.name, code))
        return CacheInfo(self.hits, self.misses, *saved)

    def load(self, key: tuple[str, str]) -> Any:
        try:
            row = _store.query(self.location.path(), lambda conn: _store.cache_get(conn, self.name, *key))
        except (sqlite3.Error, OSError) as exc:
            _store.warn_once("cache-read", f"couldn't read the cache ({exc}); computing results directly.")
            return _MISS
        if row is None:
            return _MISS
        data, sig, created = row
        if self.ttl is not None and time.time() - created > self.ttl:
            return _MISS
        if not _signing.verify(sig, self.name, *key, repr(created), data):
            return _MISS
        try:
            return pickle.loads(data)
        except Exception:
            return _MISS

    def save(self, key: tuple[str, str], value: Any) -> None:
        try:
            data = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception as exc:
            warnings.warn(f"@freshcache: {self.name} returned a value that can't be saved ({exc})", stacklevel=3)
            return
        created = time.time()
        sig = _signing.sign(self.name, *key, repr(created), data)
        try:
            _store.cache_put(_store.connect_at(self.location.path()), self.name, *key, data, sig, created)
        except (sqlite3.Error, OSError, OverflowError, MemoryError) as exc:
            _store.warn_once(
                f"cache-write:{self.name}", f"couldn't save a result of {self.name} ({type(exc).__name__}: {exc})."
            )

    def clear(self, *, stale_only: bool = False) -> int:
        keep = self.code_version() if stale_only else None
        return _store.cache_clear(_store.connect_at(self.location.path()), self.name, keep_code=keep)


@overload
def freshcache(func: Callable[P, R]) -> CachedFunction[P, R]: ...


@overload
def freshcache(
    *,
    ignore: Iterable[str] = (),
    depends: Iterable[Any] = (),
    ttl: float | str | dt.timedelta | None = None,
    dir: str | os.PathLike[str] | None = None,
    name: str | None = None,
) -> Callable[[Callable[P, R]], CachedFunction[P, R]]: ...


def freshcache(
    func: Callable[..., Any] | None = None,
    *,
    ignore: Iterable[str] = (),
    depends: Iterable[Any] = (),
    ttl: float | str | dt.timedelta | None = None,
    dir: str | os.PathLike[str] | None = None,
    name: str | None = None,
) -> Any:
    ttl_seconds = _duration.seconds(ttl)
    if func is None:
        return lambda f: _decorate(f, ignore, depends, ttl_seconds, dir, name)
    return _decorate(func, ignore, depends, ttl_seconds, dir, name)


def _decorate(
    func: Callable[..., Any],
    ignore: Iterable[str],
    depends: Iterable[Any],
    ttl: float | None,
    dir: Any,
    name: str | None,
) -> Any:
    cache = _Cache(func, ignore, dir, name, depends, ttl)

    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            return await cache.call_async(args, kwargs)

        wrapper: Any = async_wrapper
    else:

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            return cache.call(args, kwargs)

        wrapper = sync_wrapper

    cache.wrapper = wrapper
    wrapper.__noredo__ = cache
    wrapper.cache_clear = cache.clear
    wrapper.cache_info = cache.info
    wrapper.cache_key = cache.key
    wrapper.cache_name = cache.name
    wrapper.code_version = cache.code_version
    wrapper.uncached = func
    return wrapper
