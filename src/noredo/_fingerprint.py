from __future__ import annotations

import contextvars
import dataclasses
import functools
import hashlib
import importlib.machinery
import inspect
import os
import pickle
import re
import sys
import sysconfig
import types
from collections.abc import Iterable
from pathlib import Path, PurePath
from typing import Any


class UnhashableArgument(TypeError):
    pass


_CONST_TYPES = (type(None), bool, int, float, complex, str, bytes)
_SECRET = re.compile(r"(key|token|secret|passw|credential|auth)", re.IGNORECASE)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_FUNCTION_TYPES = (types.FunctionType, types.BuiltinFunctionType, types.MethodType, functools.partial)
_MAX_CONTAINER = 10_000


_WITH_CODE: contextvars.ContextVar[bool] = contextvars.ContextVar("noredo_with_code", default=False)


def value_hash(value: Any, *, with_code: bool = False) -> str:
    token = _WITH_CODE.set(with_code)
    try:
        h = hashlib.sha256()
        _feed_value(h, value, depth=0)
        return h.hexdigest()
    finally:
        _WITH_CODE.reset(token)


def _callable_id(v: Any) -> str:
    if _WITH_CODE.get():
        return code_hash(v)
    target = getattr(v, "__func__", getattr(v, "func", v))
    return f"{getattr(target, '__module__', '')}.{getattr(target, '__qualname__', type(target).__qualname__)}"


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
    elif isinstance(v, _FUNCTION_TYPES):
        h.update(b"fn:" + _callable_id(v).encode())
        if isinstance(v, functools.partial):
            _feed_value(h, (v.args, v.keywords), depth + 1)
        if isinstance(v, types.MethodType) and not isinstance(v.__self__, type):
            _feed_value(h, v.__self__, depth + 1)
    elif isinstance(v, type):
        h.update(b"type:" + _callable_id(v).encode())
    else:
        _feed_object(h, v, depth)


def _feed_object(h: Any, v: Any, depth: int) -> None:
    t = type(v)
    h.update(f"obj:{t.__module__}.{t.__qualname__}:".encode())
    if _WITH_CODE.get() and _is_user_class(t):
        h.update(b"code:" + class_hash(t).encode())
    if dataclasses.is_dataclass(v):
        for f in dataclasses.fields(v):
            h.update(f.name.encode() + b"=")
            _feed_value(h, getattr(v, f.name), depth + 1)
        return
    data = _try_pickle(v)
    if data is not None:
        h.update(b"pk:")
        h.update(data)
        return
    attrs = object_attrs(v)
    if attrs is None:
        raise UnhashableArgument(f"can't fingerprint a value of type {t.__module__}.{t.__qualname__}")
    h.update(b"state{")
    for name, val in sorted(attrs.items()):
        if _SECRET.search(name):
            continue
        try:
            part = _sub(val, depth)
        except UnhashableArgument:
            part = f"?{type(val).__module__}.{type(val).__qualname__}"
        h.update(f"{name}={part};".encode())
    h.update(b"}")


def _try_pickle(v: Any) -> bytes | None:
    try:
        return pickle.dumps(v, protocol=4)
    except Exception:
        return None


def object_attrs(v: Any) -> dict[str, Any] | None:
    attrs: dict[str, Any] = {}
    found = False
    d = getattr(v, "__dict__", None)
    if isinstance(d, dict):
        attrs.update(d)
        found = True
    for klass in type(v).__mro__:
        slots = vars(klass).get("__slots__", ())
        if isinstance(slots, str):
            slots = (slots,)
        for name in slots:
            if name in ("__dict__", "__weakref__"):
                continue
            found = True
            try:
                attrs[name] = getattr(v, name)
            except AttributeError:
                continue
    return attrs if found else None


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


def _is_user_class(c: type) -> bool:
    if c.__module__ == "__main__":
        return True
    return is_user_file(_module_file(c.__module__))


def _version_tag(module_name: str | None) -> str:
    top = (module_name or "").split(".")[0]
    mod = sys.modules.get(top)
    return f"{top}=={getattr(mod, '__version__', '')}"


_ACTIVE: contextvars.ContextVar[frozenset[int]] = contextvars.ContextVar("noredo_active", default=frozenset())


def code_hash(func: Any, extra: Iterable[Any] = ()) -> str:
    active = _ACTIVE.get()
    if id(func) in active:
        return f"cycle:{getattr(func, '__qualname__', type(func).__qualname__)}"
    token = _ACTIVE.set(active | {id(func)})
    try:
        h = hashlib.sha256()
        h.update(f"py{sys.version_info[0]}.{sys.version_info[1]}".encode())
        walker = _Walker(h)
        walker.obj(func)
        for dep in extra:
            walker.w("depends")
            walker.dependency(dep)
        return h.hexdigest()
    finally:
        _ACTIVE.reset(token)


_class_hashes: dict[type, str] = {}


def class_hash(c: type) -> str:
    if is_interactive():
        return code_hash(c)
    cached = _class_hashes.get(c)
    if cached is None:
        cached = _class_hashes[c] = code_hash(c)
    return cached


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
            if not isinstance(v.__self__, type):
                self.instance(v.__self__)
        elif isinstance(v, types.FunctionType):
            self.function(v)
        elif isinstance(v, types.ModuleType):
            self.module(v, attrs)
        elif isinstance(v, type):
            self.klass(v)
        elif callable(v) and hasattr(v, "__qualname__") and not hasattr(v, "__dict__"):
            module = getattr(v, "__module__", "") or ""
            self.w(f"lib:{module}.{v.__qualname__}:{_version_tag(module)}")
        elif isinstance(v, (list, dict, set)) and len(v) <= _MAX_CONTAINER:
            self.w(f"data:{_safe_value_hash(v)}")
        else:
            self.instance(v)

    def dependency(self, dep: Any) -> None:
        if isinstance(dep, types.ModuleType):
            self.whole_module(dep)
        elif isinstance(dep, str) and dep in sys.modules:
            self.whole_module(sys.modules[dep])
        elif isinstance(dep, PurePath):
            self.w(f"file:{_safe_value_hash(Path(dep))}")
        else:
            self.obj(dep)

    def instance(self, v: Any, depth: int = 0) -> None:
        t = type(v)
        self.w(f"instance:{t.__module__}.{t.__qualname__}")
        if id(v) in self.seen:
            return
        self.seen.add(id(v))
        if _is_user_class(t):
            self.klass(t)
        attrs = object_attrs(v)
        if not attrs:
            return
        for name, val in sorted(attrs.items(), key=lambda kv: kv[0])[:200]:
            if _SECRET.search(name):
                continue
            if _is_simple(val):
                self.w(f"attr:{name}={val!r}")
            elif (
                depth < 2
                and not isinstance(val, (types.ModuleType, type, *_FUNCTION_TYPES))
                and object_attrs(val) is not None
            ):
                self.w(f"attr:{name}")
                self.instance(val, depth + 1)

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
        strings = _string_consts(f.__code__)
        self.code(f.__code__)
        g = f.__globals__
        builtins = g.get("__builtins__", {})
        lookups = names | frozenset(s for s in strings if "." not in s)
        for name in sorted(names):
            if name in g:
                self.w(f"global:{name}")
                self.obj(g[name], lookups)
            elif not (isinstance(builtins, dict) and name in builtins) and not hasattr(builtins, name):
                self.w(f"missing:{name}")
        for name in sorted(strings - names):
            if "." not in name and name in g and _is_code_object(g[name]):
                self.w(f"lookup:{name}")
                self.obj(g[name], lookups)
            elif name in sys.modules:
                if is_user_file(getattr(sys.modules[name], "__file__", None)):
                    self.w(f"import:{name}")
                    self.whole_module(sys.modules[name])
            else:
                source = _user_module_source(name)
                if source is not None:
                    self.w(f"source:{name}:{source}")
        for name, cell in zip(f.__code__.co_freevars, f.__closure__ or (), strict=False):
            try:
                contents = cell.cell_contents
            except ValueError:
                continue
            self.w(f"free:{name}")
            self.obj(contents, lookups)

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

    def whole_module(self, m: types.ModuleType) -> None:
        if not is_user_file(getattr(m, "__file__", None)):
            self.w(f"lib:{m.__name__}:{_version_tag(m.__name__)}")
            return
        if id(m) in self.seen:
            return
        self.seen.add(id(m))
        self.w(f"module:{m.__name__}")
        for name, member in sorted(vars(m).items()):
            if name.startswith("__"):
                continue
            if _is_code_object(member) and getattr(member, "__module__", None) == m.__name__:
                self.w(f"def:{name}")
                self.obj(member)
            elif isinstance(member, _CONST_TYPES):
                self.w(f"const:{name}={member!r}")

    def klass(self, c: type) -> None:
        if not _is_user_class(c):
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


@functools.lru_cache(maxsize=4096)
def _user_module_path(name: str) -> str | None:
    search: list[str] | None = None
    spec = None
    for part in name.split("."):
        try:
            spec = importlib.machinery.PathFinder.find_spec(part, search)
        except (ImportError, ValueError):
            return None
        if spec is None:
            return None
        locations = spec.submodule_search_locations
        search = list(locations) if locations is not None else None
    origin = getattr(spec, "origin", None)
    if not origin or not origin.endswith(".py") or not is_user_file(origin):
        return None
    return str(origin)


def _user_module_source(name: str) -> str | None:
    path = _user_module_path(name)
    if path is None:
        return None
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _is_simple(v: Any) -> bool:
    if isinstance(v, _CONST_TYPES):
        return True
    return isinstance(v, (tuple, list)) and len(v) <= 100 and all(isinstance(x, _CONST_TYPES) for x in v)


def _is_code_object(v: Any) -> bool:
    return isinstance(v, (types.FunctionType, type, functools.partial))


def _all_names(co: types.CodeType) -> frozenset[str]:
    names = set(co.co_names)
    for c in co.co_consts:
        if isinstance(c, types.CodeType):
            names |= _all_names(c)
    return frozenset(names)


def _string_consts(co: types.CodeType) -> frozenset[str]:
    found: set[str] = set()
    for c in co.co_consts:
        if isinstance(c, types.CodeType):
            found |= _string_consts(c)
        elif isinstance(c, str) and len(c) <= 200 and _IDENTIFIER.match(c):
            found.add(c)
    return frozenset(found)


def _safe_value_hash(v: Any) -> str:
    try:
        return value_hash(v, with_code=True)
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


def notebook_cell() -> int | None:
    ipython = sys.modules.get("IPython")
    if ipython is None:
        return None
    get = getattr(ipython, "get_ipython", None)
    shell = get() if callable(get) else None
    count = getattr(shell, "execution_count", None)
    return count if isinstance(count, int) else None


def signature_of(func: Any) -> inspect.Signature | None:
    try:
        return inspect.signature(func)
    except (TypeError, ValueError):
        return None
