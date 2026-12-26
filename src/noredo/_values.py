from __future__ import annotations

import collections
import copyreg
import dataclasses
import enum
import functools
import hashlib
import io
import pickle
import re
import stat
import types
from collections.abc import Mapping
from pathlib import Path, PurePath
from typing import Any

from . import _signing
from ._origin import is_user_class, public_module, qualified_name


class UnhashableArgument(TypeError):
    pass


CONST_TYPES = (type(None), bool, int, float, complex, str, bytes)
FUNCTION_TYPES = (types.FunctionType, types.BuiltinFunctionType, types.MethodType, functools.partial)
MAX_DEPTH = 150

_ALWAYS_SECRET = frozenset({"password", "passwd", "passphrase", "secret", "authorization", "credential", "credentials"})
_KEY_KINDS = frozenset({"api", "secret", "private", "access", "auth", "signing", "encryption", "service"})
_TOKEN_KINDS = frozenset({"api", "access", "auth", "bearer", "refresh", "session", "oauth", "jwt", "bot", "id"})
_LEGACY_SECRET = re.compile(r"(key|token|secret|passw|credential|auth)", re.IGNORECASE)
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def is_secret(name: str, value: object) -> bool:
    if not isinstance(value, (str, bytes)) and not hasattr(type(value), "get_secret_value"):
        return False
    words = [word.lower() for word in _WORDS.findall(name)]
    if not words:
        return False
    if _ALWAYS_SECRET.intersection(words) or words == ["token"] or words[-1] in ("apikey", "authtoken"):
        return True
    before = words[-2] if len(words) > 1 else ""
    return (words[-1] == "key" and before in _KEY_KINDS) or (words[-1] == "token" and before in _TOKEN_KINDS)


def value_hash(value: Any, *, with_code: bool = False, files: bool = True, legacy: bool = False) -> str:
    h = hashlib.sha256()
    try:
        _Hasher(with_code, files, legacy).feed(h, value, 0)
    except RecursionError:
        raise UnhashableArgument("value is nested too deeply to fingerprint") from None
    return h.hexdigest()


class _Hasher:
    def __init__(self, with_code: bool, files: bool, legacy: bool) -> None:
        self.with_code = with_code
        self.files = files
        self.legacy = legacy
        self.active: dict[int, int] = {}
        self.known: dict[int, tuple[Any, str]] = {}

    def feed(self, h: Any, v: Any, depth: int) -> None:
        t = type(v)
        if v is None or t is bool:
            h.update(f"<{v!r}>".encode())
        elif t is int or t is float or t is complex:
            h.update(f"{t.__name__}:{v!r};".encode())
        elif t is str:
            data = v.encode("utf-8", "surrogatepass")
            h.update(b"s%d:" % len(data))
            h.update(data)
        elif t is bytes or t is bytearray:
            h.update(b"b%d:" % len(v))
            h.update(v)
        else:
            self._nested(h, v, depth)

    def _nested(self, h: Any, v: Any, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise UnhashableArgument("value is nested too deeply to fingerprint")
        started = self.active.get(id(v))
        if started is not None:
            h.update(b"cycle:%d;" % (depth - started))
            return
        self.active[id(v)] = depth
        try:
            self._compound(h, v, depth)
        finally:
            del self.active[id(v)]

    def _digest(self, v: Any, depth: int) -> str:
        h = hashlib.sha256()
        self.feed(h, v, depth + 1)
        return h.hexdigest()

    def _compound(self, h: Any, v: Any, depth: int) -> None:
        t = type(v)
        if t is list or t is tuple:
            h.update(b"%s%d[" % (t.__name__.encode(), len(v)))
            for item in v:
                self.feed(h, item, depth + 1)
            h.update(b"]")
        elif t is dict:
            self._mapping(h, v, depth)
        elif t is set or t is frozenset:
            items = sorted(self._digest(item, depth) for item in v)
            h.update(b"set%d{" % len(items) + ",".join(items).encode() + b"}")
        elif isinstance(v, PurePath):
            self._path(h, v)
        elif isinstance(v, FUNCTION_TYPES):
            h.update(b"fn:" + self._callable_id(v).encode())
            if isinstance(v, functools.partial):
                self.feed(h, (v.args, v.keywords), depth + 1)
            if isinstance(v, types.MethodType) and not isinstance(v.__self__, type):
                self.feed(h, v.__self__, depth + 1)
        elif isinstance(v, type):
            h.update(b"type:" + self._callable_id(v).encode())
        elif isinstance(v, enum.Enum) and not self.legacy:
            h.update(f"enum:{self._module(t)}.{t.__qualname__}.{v.name}=".encode())
            self.feed(h, v.value, depth + 1)
        else:
            self._object(h, v, depth)

    def _mapping(self, h: Any, v: Mapping[Any, Any], depth: int) -> None:
        pairs = sorted((self._digest(k, depth), self._digest(val, depth)) for k, val in v.items())
        h.update(b"d%d{" % len(pairs))
        for k, val in pairs:
            h.update(k.encode() + b"=" + val.encode() + b";")
        h.update(b"}")

    def _path(self, h: Any, v: PurePath) -> None:
        text = str(v).encode("utf-8", "surrogatepass")
        h.update(b"path:" + text if self.legacy else b"path%d:" % len(text) + text)
        if self.files and isinstance(v, Path):
            try:
                found = v.stat()
            except (OSError, ValueError):
                return
            if not stat.S_ISDIR(found.st_mode):
                h.update(b"@%d:%d" % (found.st_size, found.st_mtime_ns))

    def _module(self, t: type) -> str:
        if self.with_code:
            return public_module(t.__module__)
        return "__main__" if t.__module__ == "__mp_main__" else t.__module__

    def _callable_id(self, v: Any) -> str:
        target = getattr(v, "__func__", getattr(v, "func", v))
        name = getattr(target, "__qualname__", type(target).__qualname__)
        if self.with_code or ("<" in name and not self.legacy):
            from ._code import code_hash

            return code_hash(v)
        return f"{getattr(target, '__module__', '')}.{name}"

    def _object(self, h: Any, v: Any, depth: int) -> None:
        t = type(v)
        h.update(f"obj:{self._module(t)}.{t.__qualname__}:".encode())
        if self.with_code and is_user_class(t):
            from ._code import class_hash

            h.update(b"code:" + class_hash(t).encode())
        if dataclasses.is_dataclass(v):
            for f in dataclasses.fields(v):
                h.update(f.name.encode() + b"=")
                self.feed(h, getattr(v, f.name, None), depth + 1)
            return
        if self.legacy:
            self._legacy_state(h, v, depth)
            return
        known = self.known.get(id(v))
        if known is None:
            inner = hashlib.sha256()
            self._state(inner, v, depth)
            known = self.known[id(v)] = (v, inner.hexdigest())
        h.update(b"state:" + known[1].encode())

    def _state(self, h: Any, v: Any, depth: int) -> None:
        t = type(v)
        if t.__module__ == "numpy" and t.__name__ == "ndarray" and not v.dtype.hasobject:
            h.update(f"array:{v.dtype!r}:{v.shape}:".encode())
            h.update(v.tobytes())
            return
        parts = _reduce(v)
        if parts is None:
            attrs = None if isinstance(v, io.IOBase) else object_attrs(v)
            if attrs is None:
                raise UnhashableArgument(f"can't fingerprint a value of type {t.__module__}.{t.__qualname__}")
            self._attributes(h, t, attrs, depth)
            return
        if isinstance(parts, str):
            h.update(b"global:" + parts.encode())
            return
        make, args = parts[:2]
        state, items, pairs = (*parts[2:], None, None, None)[:3]
        h.update(f"make:{qualified_name(make)}:".encode())
        self.feed(h, tuple(arg for arg in args if arg is not t), depth + 1)
        attrs = _named_state(state)
        if attrs is not None:
            self._attributes(h, t, attrs, depth)
        elif state is not None:
            self.feed(h, state, depth + 1)
        if items is not None:
            self.feed(h, list(items), depth + 1)
        if pairs is not None:
            ordered = isinstance(v, collections.OrderedDict)
            self.feed(h, [tuple(pair) for pair in pairs] if ordered else dict(pairs), depth + 1)

    def _attributes(self, h: Any, t: type, attrs: dict[str, Any], depth: int) -> None:
        h.update(b"state{")
        derived = _legacy_secrets(attrs) if self.legacy else derived_names(t)
        for name, val in sorted(attrs.items()):
            if name in derived:
                continue
            if self.with_code and is_secret(name, val):
                part = "secret:" + _signing.sign("secret", repr(_reveal(val))).hex()
            else:
                try:
                    part = self._digest(val, depth)
                except UnhashableArgument:
                    part = f"?{type(val).__module__}.{type(val).__qualname__}"
            h.update(f"{name}={part};".encode())
        h.update(b"}")

    def _legacy_state(self, h: Any, v: Any, depth: int) -> None:
        try:
            data = pickle.dumps(v, protocol=4)
        except Exception:
            attrs = object_attrs(v)
            if attrs is None:
                raise UnhashableArgument(f"can't fingerprint a value of type {type(v).__qualname__}") from None
            self._attributes(h, type(v), attrs, depth)
        else:
            h.update(b"pk:")
            h.update(data)


def _reveal(value: Any) -> Any:
    reveal = getattr(value, "get_secret_value", None)
    return reveal() if callable(reveal) else value


def _reduce(v: Any) -> Any:
    reducer: Any = copyreg.dispatch_table.get(type(v))
    try:
        return reducer(v) if reducer is not None else v.__reduce_ex__(4)
    except Exception:
        return None


def _named_state(state: Any) -> dict[str, Any] | None:
    if isinstance(state, tuple) and len(state) == 2 and isinstance(state[1], dict):
        if state[0] is not None and not isinstance(state[0], dict):
            return None
        state = {**(state[0] or {}), **state[1]}
    if isinstance(state, dict) and all(isinstance(name, str) for name in state):
        return state
    return None


def _legacy_secrets(attrs: dict[str, Any]) -> frozenset[str]:
    return frozenset(name for name in attrs if _LEGACY_SECRET.search(name))


def derived_names(t: type) -> frozenset[str]:
    return frozenset(
        name
        for klass in t.__mro__
        for name, member in vars(klass).items()
        if isinstance(member, functools.cached_property)
    )


def object_attrs(v: Any) -> dict[str, Any] | None:
    attrs: dict[str, Any] = {}
    found = False
    try:
        own = getattr(v, "__dict__", None)
    except Exception:
        own = None
    if isinstance(own, dict):
        attrs.update(own)
        found = True
    for klass in type(v).__mro__:
        if "__slots__" not in vars(klass):
            continue
        for name, slot in list(vars(klass).items()):
            if isinstance(slot, types.MemberDescriptorType):
                found = True
                try:
                    attrs[name] = slot.__get__(v, type(v))
                except AttributeError:
                    continue
    return attrs if found else None
