from __future__ import annotations

import dataclasses
import functools
import hashlib
import inspect
import os
import pickle
import sys
import sysconfig
import types
from pathlib import Path, PurePath
from typing import Any


class UnhashableArgument(TypeError):
    pass


def value_hash(value: Any) -> str:
    h = hashlib.sha256()
    _feed_value(h, value, depth=0)
    return h.hexdigest()


def _feed_value(h: Any, v: Any, depth: int) -> None:
    if depth > 50:
        raise UnhashableArgument("value is nested too deeply to fingerprint")
    t = type(v)
    if v is None or t is bool:
        h.update(f"<{v!r}>".encode())
    elif t is int or t is float or t is complex:
        h.update(f"{t.__name__}:{v!r};".encode())
    elif t is str:
        b = v.encode("utf-8", "surrogatepass")
        h.update(b"s%d:" % len(b))
        h.update(b)
    elif t is bytes or t is bytearray:
        h.update(b"b%d:" % len(v))
        h.update(bytes(v))
    elif t is list or t is tuple:
        h.update(b"%s%d[" % (t.__name__.encode(), len(v)))
        for item in v:
            _feed_value(h, item, depth + 1)
        h.update(b"]")
    elif t is dict:
        pairs = sorted((_sub(k, depth), _sub(val, depth)) for k, val in v.items())
        h.update(b"d%d{" % len(pairs))
        for k, val in pairs:
            h.update(k.encode() + b"=" + val.encode() + b";")
        h.update(b"}")
    elif t is set or t is frozenset:
        items = sorted(_sub(item, depth) for item in v)
        h.update(b"set%d{" % len(items) + ",".join(items).encode() + b"}")
    elif isinstance(v, PurePath):
        h.update(b"path:" + str(v).encode("utf-8", "surrogatepass"))
        if isinstance(v, Path):
            try:
                st = v.stat()
            except OSError:
                pass
            else:
                if not v.is_dir():
                    h.update(b"@%d:%d" % (st.st_size, st.st_mtime_ns))
    elif dataclasses.is_dataclass(v) and not isinstance(v, type):
        h.update(f"dc:{t.__module__}.{t.__qualname__}(".encode())
        for f in dataclasses.fields(v):
            h.update(f.name.encode() + b"=")
            _feed_value(h, getattr(v, f.name), depth + 1)
        h.update(b")")
    else:
        try:
            data = pickle.dumps(v, protocol=4)
        except Exception as exc:
            raise UnhashableArgument(
                f"can't fingerprint a value of type {t.__module__}.{t.__qualname__}: {exc}"
            ) from None
        h.update(f"pk:{t.__module__}.{t.__qualname__}:".encode())
        h.update(data)


def _sub(v: Any, depth: int) -> str:
    h = hashlib.sha256()
    _feed_value(h, v, depth + 1)
    return h.hexdigest()


@functools.lru_cache(maxsize=1)
def _library_dirs() -> tuple[str, ...]:
    dirs: set[str] = set()
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        p = sysconfig.get_paths().get(key)
        if p:
            dirs.add(p)
    for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix):
        dirs.add(p)
    for p in sys.path:
        if "site-packages" in p or "dist-packages" in p:
            dirs.add(p)
    return tuple(os.path.normcase(os.path.realpath(d)) for d in dirs if d)


def is_user_file(filename: str | None) -> bool:
    if not filename:
        return False
    if filename.startswith("<"):
        return not filename.startswith("<frozen")
    path = os.path.normcase(os.path.realpath(filename))
    return not any(path == d or path.startswith(d + os.sep) for d in _library_dirs())


def _module_file(module_name: str | None) -> str | None:
    mod = sys.modules.get(module_name or "")
    return getattr(mod, "__file__", None) if mod else None


def _version_tag(module_name: str | None) -> str:
    top = (module_name or "").split(".")[0]
    mod = sys.modules.get(top)
    return f"{top}=={getattr(mod, '__version__', '')}"


def code_hash(func: Any) -> str:
    h = hashlib.sha256()
    h.update(f"py{sys.version_info[0]}.{sys.version_info[1]}".encode())
    _Walker(h).obj(func)
    return h.hexdigest()


_CONST_TYPES = (type(None), bool, int, float, complex, str, bytes)


class _Walker:
    def __init__(self, h: Any) -> None:
        self.h = h
        self.seen: set[int] = set()

    def w(self, s: str) -> None:
        self.h.update(s.encode("utf-8", "surrogatepass") + b"\x00")

    def obj(self, v: Any, attrs: frozenset[str] = frozenset()) -> None:
        while True:
            inner = getattr(v, "__wrapped__", None)
            if inner is None or inner is v:
                break
            v = inner

        if isinstance(v, _CONST_TYPES):
            self.w(f"const:{v!r}")
        elif isinstance(v, (tuple, frozenset)) and len(v) <= 1000 and all(isinstance(x, _CONST_TYPES) for x in v):
            self.w(f"const:{sorted(map(repr, v)) if isinstance(v, frozenset) else v!r}")
        elif isinstance(v, functools.partial):
            self.w("partial")
            self.obj(v.func)
            self.w(f"args:{_safe_value_hash(v.args)}:{_safe_value_hash(v.keywords)}")
        elif isinstance(v, types.MethodType):
            self.obj(v.__func__)
        elif isinstance(v, types.FunctionType):
            self.function(v)
        elif isinstance(v, types.ModuleType):
            self.module(v, attrs)
        elif isinstance(v, type):
            self.klass(v)
        elif callable(v) and hasattr(v, "__qualname__"):
            self.w(f"lib:{getattr(v, '__module__', '')}.{v.__qualname__}:{_version_tag(getattr(v, '__module__', ''))}")
        else:
            t = type(v)
            self.w(f"instance:{t.__module__}.{t.__qualname__}")

    def function(self, f: types.FunctionType) -> None:
        if not is_user_file(f.__code__.co_filename):
            self.w(f"lib:{f.__module__}.{f.__qualname__}:{_version_tag(f.__module__)}")
            return
        if id(f) in self.seen:
            self.w(f"seen:{f.__qualname__}")
            return
        self.seen.add(id(f))
        self.w(f"fn:{f.__qualname__}")
        self.w(f"defaults:{_safe_value_hash(f.__defaults__)}:{_safe_value_hash(f.__kwdefaults__)}")
        names = _all_names(f.__code__)
        self.code(f.__code__)
        g = f.__globals__
        builtins = g.get("__builtins__", {})
        for name in sorted(names):
            if name in g:
                self.w(f"global:{name}")
                self.obj(g[name], names)
            elif not (isinstance(builtins, dict) and name in builtins) and not hasattr(builtins, name):
                self.w(f"missing:{name}")
        for name, cell in zip(f.__code__.co_freevars, f.__closure__ or (), strict=False):
            try:
                contents = cell.cell_contents
            except ValueError:
                continue
            self.w(f"free:{name}")
            self.obj(contents, names)

    def code(self, co: types.CodeType) -> None:
        self.h.update(co.co_code)
        self.w("names:" + ",".join(co.co_names))
        self.w("vars:" + ",".join(co.co_varnames) + "|" + ",".join(co.co_freevars))
        for c in co.co_consts:
            if isinstance(c, types.CodeType):
                self.w("code")
                self.code(c)
            else:
                self.w(f"c:{c!r}")

    def module(self, m: types.ModuleType, attrs: frozenset[str]) -> None:
        if not is_user_file(getattr(m, "__file__", None)):
            self.w(f"lib:{m.__name__}:{_version_tag(m.__name__)}")
            return
        self.w(f"mod:{m.__name__}")
        for name in sorted(attrs):
            if name in vars(m):
                self.w(f"attr:{name}")
                self.obj(vars(m)[name], attrs)

    def klass(self, c: type) -> None:
        if not is_user_file(_module_file(c.__module__)):
            self.w(f"lib:{c.__module__}.{c.__qualname__}:{_version_tag(c.__module__)}")
            return
        if id(c) in self.seen:
            self.w(f"seen:{c.__qualname__}")
            return
        self.seen.add(id(c))
        self.w(f"class:{c.__qualname__}:" + ",".join(f"{b.__module__}.{b.__qualname__}" for b in c.__bases__))
        for name, member in sorted(vars(c).items()):
            if isinstance(member, (staticmethod, classmethod)):
                member = member.__func__
            if isinstance(member, property):
                for part in (member.fget, member.fset, member.fdel):
                    if part is not None:
                        self.w(f"prop:{name}")
                        self.obj(part)
            elif isinstance(member, types.FunctionType):
                self.w(f"method:{name}")
                self.function(member)
            elif isinstance(member, _CONST_TYPES) and not name.startswith("__"):
                self.w(f"classattr:{name}={member!r}")
        for base in c.__bases__:
            if base is not object:
                self.klass(base)


def _all_names(co: types.CodeType) -> frozenset[str]:
    names = set(co.co_names)
    for c in co.co_consts:
        if isinstance(c, types.CodeType):
            names |= _all_names(c)
    return frozenset(names)


def _safe_value_hash(v: Any) -> str:
    try:
        return value_hash(v)
    except UnhashableArgument:
        return f"unhashable:{type(v).__qualname__}"


def callable_name(func: Any) -> str:
    module = getattr(func, "__module__", None) or "unknown"
    if module == "__main__":
        main = sys.modules.get("__main__")
        file = getattr(main, "__file__", None)
        module = Path(file).stem if file else "__main__"
    return f"{module}.{getattr(func, '__qualname__', getattr(func, '__name__', 'func'))}"


def is_interactive() -> bool:
    main = sys.modules.get("__main__")
    return main is None or not hasattr(main, "__file__") or "ipykernel" in sys.modules


def signature_of(func: Any) -> inspect.Signature | None:
    try:
        return inspect.signature(func)
    except (TypeError, ValueError):
        return None
