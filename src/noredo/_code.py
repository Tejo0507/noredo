from __future__ import annotations

import ast
import contextlib
import contextvars
import dataclasses
import dis
import enum
import functools
import hashlib
import importlib.util
import inspect
import re
import sys
import types
import typing
from collections.abc import Generator, Iterable
from pathlib import Path, PurePath
from typing import Any

from ._origin import (
    is_interactive,
    is_user_class,
    is_user_function,
    is_user_module,
    library_version,
    public_module,
    qualified_name,
    user_module_path,
)
from ._values import CONST_TYPES, FUNCTION_TYPES, UnhashableArgument, derived_names, is_secret, object_attrs, value_hash

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")
_ADDRESS = re.compile(r" at 0x[0-9A-Fa-f]+")
_CONTAINERS = (list, tuple, dict, set, frozenset)
_PLACE_NAMES = frozenset(
    {"__file__", "__name__", "__spec__", "__loader__", "__package__", "__path__", "__builtins__", "__cached__"}
)
_ANNOTATION_MEMBERS = frozenset({"__annotate__", "__annotate_func__"})
_ARRAY_LIBRARIES = frozenset({"numpy", "pandas", "polars"})
_MAX_DEPTH = 12
_IMPORT_NAME = dis.opmap["IMPORT_NAME"]
_NO_NAMES: frozenset[str] = frozenset()

_ACTIVE: contextvars.ContextVar[frozenset[int]] = contextvars.ContextVar("noredo_active", default=frozenset())
_class_hashes: dict[type, str] = {}


@dataclasses.dataclass(frozen=True)
class CodeVersion:
    digest: str
    parts: dict[str, str]


def code_version(func: Any, depends: Iterable[Any] = ()) -> CodeVersion:
    active = _ACTIVE.get()
    if id(func) in active:
        return CodeVersion(f"cycle:{qualified_name(func)}", {})
    token = _ACTIVE.set(active | {id(func)})
    try:
        walker = _Walker()
        walker.obj(func)
        for index, dep in enumerate(depends):
            walker.dependency(dep, index)
        return walker.result()
    finally:
        _ACTIVE.reset(token)


def code_hash(func: Any, depends: Iterable[Any] = ()) -> str:
    return code_version(func, depends).digest


def code_text_hash(co: types.CodeType) -> str:
    walker = _Walker()
    walker.code(co)
    return walker.h.hexdigest()


def class_hash(c: type) -> str:
    if is_interactive():
        return code_hash(c)
    known = _class_hashes.get(c)
    if known is None:
        known = code_hash(c)
        if not _ACTIVE.get():
            _class_hashes[c] = known
    return known


class _Walker:
    def __init__(self) -> None:
        self.h = hashlib.sha256()
        self.parts: dict[str, str] = {}
        self.labels: dict[int, tuple[Any, str]] = {}
        self.visited: dict[int, Any] = {}
        self.globals: set[tuple[int, str]] = set()
        self.modules: set[tuple[int, frozenset[str]]] = set()
        self.sources: set[str] = set()

    def result(self) -> CodeVersion:
        self.parts["Python"] = f"{sys.version_info[0]}.{sys.version_info[1]}"
        total = hashlib.sha256(self.h.digest())
        for label, digest in sorted(self.parts.items()):
            total.update(f"{label}={digest}\0".encode())
        return CodeVersion(total.hexdigest(), {label: digest[:16] for label, digest in self.parts.items()})

    def w(self, text: str) -> None:
        self.h.update(text.encode("utf-8", "surrogatepass") + b"\x00")

    @contextlib.contextmanager
    def part(self, label: str, owner: Any = None) -> Generator[None, None, None]:
        name, copy = label, 1
        while name in self.parts:
            copy += 1
            name = f"{label} #{copy}"
        self.parts[name] = ""
        if owner is not None:
            self.labels[id(owner)] = (owner, name)
        outer, self.h = self.h, hashlib.sha256()
        try:
            yield
        finally:
            self.parts[name] = self.h.hexdigest()
            self.h = outer
        self.w(f"part:{name}")

    def first_visit(self, v: Any) -> bool:
        if id(v) in self.visited:
            return False
        self.visited[id(v)] = v
        return True

    def library(self, module_name: str | None) -> None:
        version = library_version(module_name) if module_name else None
        if version is not None and module_name is not None:
            self.parts[f"{module_name.split('.')[0]} (library)"] = version

    def obj(self, v: Any, lookups: frozenset[str] = _NO_NAMES, depth: int = 0) -> None:
        for _ in range(50):
            inner = _wrapped(v)
            if inner is None:
                break
            self.wrapper(v, lookups)
            v = inner

        if isinstance(v, CONST_TYPES):
            self.w(f"const:{v!r}")
        elif isinstance(v, enum.Enum):
            self.w(f"member:{v.name}")
            self.klass(type(v))
        elif isinstance(v, functools.partial):
            self.w("partial")
            self.obj(v.func, lookups, depth)
            self.obj(v.args, lookups, depth)
            self.obj(v.keywords, lookups, depth)
        elif isinstance(v, types.MethodType):
            self.obj(v.__func__, lookups, depth)
            if not isinstance(v.__self__, type):
                self.obj(v.__self__, lookups, depth)
        elif isinstance(v, types.FunctionType):
            self.function(v)
        elif isinstance(v, types.ModuleType):
            self.module(v, lookups)
        elif isinstance(v, type):
            self.klass(v)
        elif type(v) in _CONTAINERS:
            self.container(v, lookups, depth)
        elif isinstance(v, types.BuiltinFunctionType) or (hasattr(v, "__qualname__") and not hasattr(v, "__dict__")):
            self.w(f"library:{qualified_name(v)}")
            self.library(getattr(v, "__module__", None))
        elif _is_library_value(v):
            self.w(f"value:{_value_or_type(v)}")
        else:
            self.instance(v, lookups, depth)

    def wrapper(self, v: Any, lookups: frozenset[str]) -> None:
        cache = getattr(v, "__noredo__", None)
        if cache is not None and cache.wrapper is v:
            self.w("freshcache")
            for index, dep in enumerate(cache.depends):
                self.dependency(dep, index)
        elif isinstance(v, types.FunctionType):
            self.function(v)
        else:
            self.w(f"wrapper:{type(v).__module__}.{type(v).__qualname__}")

    def container(self, v: Any, lookups: frozenset[str], depth: int) -> None:
        if _is_plain(v):
            self.w(f"data:{value_hash(v, files=False)}")
            return
        self.w(f"{type(v).__name__}:{len(v)}")
        if depth > _MAX_DEPTH or not self.first_visit(v):
            return
        if isinstance(v, dict):
            for key, val in v.items():
                self.w(f"key:{_value_or_type(key)}")
                self.obj(val, lookups, depth + 1)
        elif isinstance(v, (set, frozenset)):
            for digest in sorted(_value_or_type(item) for item in v):
                self.w(digest)
        else:
            for item in v:
                self.obj(item, lookups, depth + 1)

    def dependency(self, dep: Any, index: int) -> None:
        self.w("depends")
        if isinstance(dep, types.ModuleType):
            self.whole_module(dep)
        elif isinstance(dep, PurePath):
            with self.part(f"{dep} (file)"):
                self.w(_file_digest(Path(dep)))
        elif isinstance(dep, str) and dep in sys.modules:
            self.whole_module(sys.modules[dep])
        elif isinstance(dep, str) and _IDENTIFIER.match(dep) and user_module_path(dep):
            self.source(dep)
        else:
            with self.part(f"depends[{index}]"):
                self.obj(dep)

    def instance(self, v: Any, lookups: frozenset[str], depth: int) -> None:
        t = type(v)
        self.w(f"instance:{qualified_name(t)}")
        if depth > _MAX_DEPTH or not self.first_visit(v) or _is_logger(v):
            return
        attrs = object_attrs(v) or {}
        if not is_user_class(t):
            self.library_instance(attrs, lookups, depth)
            return
        self.klass(t)
        if isinstance(v, _CONTAINERS):
            self.container(next(kind for kind in _CONTAINERS if isinstance(v, kind))(v), lookups, depth)
        derived = derived_names(t)
        for name, val in sorted(attrs.items()):
            if name not in derived and not is_secret(name, val):
                self.w(f"attr:{name}")
                self.obj(val, lookups, depth + 1)

    def library_instance(self, attrs: dict[str, Any], lookups: frozenset[str], depth: int) -> None:
        for name, val in sorted(attrs.items())[:200]:
            if is_secret(name, val):
                continue
            public = not name.startswith("_")
            if _is_simple(val) or (public and type(val) in _CONTAINERS and _is_plain(val)):
                self.w(f"attr:{name}={value_hash(val, files=False)}")
            elif isinstance(val, (types.ModuleType, type, *FUNCTION_TYPES)):
                continue
            elif _is_library_value(val) and (public or object_attrs(val) is not None):
                self.w(f"attr:{name}={_value_or_type(val)}")
            elif depth < 2 and object_attrs(val) is not None:
                self.w(f"attr:{name}")
                self.instance(val, lookups, depth + 1)

    def function(self, f: types.FunctionType) -> None:
        if not is_user_function(f):
            self.w(f"library:{f.__module__}.{f.__qualname__}")
            self.library(f.__module__)
            return
        if id(f) in self.labels:
            self.w(f"part:{self.labels[id(f)][1]}")
            return
        with self.part(qualified_name(f), f):
            self.w("defaults")
            self.obj(f.__defaults__)
            self.obj(f.__kwdefaults__)
            self.code(f.__code__)
            self.names(f)

    def names(self, f: types.FunctionType) -> None:
        names, strings = _all_names(f.__code__), _string_consts(f.__code__)
        lookups = names | frozenset(s for s in strings if "." not in s)
        for name in sorted(names & f.__globals__.keys()):
            self.named(name, f.__globals__, lookups)
        for module_name in sorted(_imported_modules(f)):
            self.imported(module_name)
        for name in sorted(strings - names):
            value = f.__globals__.get(name)
            if isinstance(value, (types.FunctionType, type, functools.partial)) or _wrapped(value) is not None:
                self.named(name, f.__globals__, lookups)
            else:
                path = user_module_path(name)
                if path is not None and (not _same_file(path, f.__code__.co_filename) or "import_module" in names):
                    self.source(name)
                elif path is None and is_user_module(sys.modules.get(name)):
                    self.whole_module(sys.modules[name])
        for name, cell in zip(f.__code__.co_freevars, f.__closure__ or (), strict=False):
            try:
                contents = cell.cell_contents
            except ValueError:
                continue
            self.w(f"free:{name}")
            self.obj(contents, lookups)

    def named(self, name: str, scope: dict[str, Any], lookups: frozenset[str]) -> None:
        if name in _PLACE_NAMES:
            return
        value = scope[name]
        self.w(f"global:{name}")
        if isinstance(value, (*FUNCTION_TYPES, types.ModuleType, type)) or _wrapped(value) is not None:
            self.obj(value, lookups)
            return
        label = f"{public_module(scope.get('__name__'))}.{name}"
        if (id(scope), name) in self.globals:
            self.w(f"seen:{label}")
            return
        self.globals.add((id(scope), name))
        with self.part(label):
            self.obj(value, lookups)

    def code(self, co: types.CodeType) -> None:
        self.h.update(co.co_code)
        self.h.update(getattr(co, "co_exceptiontable", b""))
        self.w(f"args:{co.co_argcount}:{co.co_posonlyargcount}:{co.co_kwonlyargcount}:{co.co_flags}")
        self.w("names:" + ",".join(co.co_names))
        self.w("vars:" + ",".join(co.co_varnames) + "|" + ",".join(co.co_freevars))
        for const in co.co_consts:
            if isinstance(const, types.CodeType):
                self.w("code")
                self.code(const)
            else:
                self.w(f"c:{_value_or_type(const)}")

    def module(self, m: types.ModuleType, attrs: frozenset[str]) -> None:
        self.w(f"module:{m.__name__}")
        if not is_user_module(m):
            self.library(m.__name__)
            return
        if (id(m), attrs) in self.modules:
            return
        self.modules.add((id(m), attrs))
        for name in sorted(attrs & vars(m).keys()):
            self.named(name, vars(m), attrs)

    def whole_module(self, m: types.ModuleType) -> None:
        self.w(f"whole:{m.__name__}")
        if not is_user_module(m):
            self.library(m.__name__)
            return
        if not self.first_visit(m):
            return
        for name, member in sorted(vars(m).items()):
            if name.startswith("__"):
                continue
            if isinstance(member, (types.FunctionType, type, functools.partial)) or _wrapped(member) is not None:
                if getattr(member, "__module__", m.__name__) == m.__name__:
                    self.named(name, vars(m), _NO_NAMES)
            elif isinstance(member, (*CONST_TYPES, *_CONTAINERS)) or _is_library_value(member):
                self.named(name, vars(m), _NO_NAMES)

    def imported(self, name: str) -> None:
        if user_module_path(name) is not None:
            self.source(name)
        elif is_user_module(sys.modules.get(name)):
            self.whole_module(sys.modules[name])
        else:
            self.library(name)

    def source(self, name: str) -> None:
        self.w(f"source:{name}")
        waiting = [name]
        while waiting:
            current = waiting.pop()
            path = user_module_path(current)
            if path is None:
                self.library(current)
                continue
            if path in self.sources:
                continue
            self.sources.add(path)
            digest, imports = _read_source(path, current)
            self.parts[f"{current} (module)"] = digest
            waiting.extend(sorted(imports))

    def klass(self, c: type) -> None:
        if not is_user_class(c):
            self.w(f"library:{c.__module__}.{c.__qualname__}")
            self.library(c.__module__)
            return
        if id(c) in self.labels:
            self.w(f"part:{self.labels[id(c)][1]}")
            return
        with self.part(qualified_name(c), c):
            self.w("bases:" + ",".join(qualified_name(base) for base in c.__bases__))
            for base in (*c.__bases__, type(c)):
                if base is not object and base is not type:
                    self.klass(base)
            is_enum = issubclass(c, enum.Enum)
            for name, option in _enum_options(c).items():
                self.w(f"option:{name}")
                self.obj(option.value)
            for name, member in sorted(vars(c).items()):
                if not _is_bookkeeping(name, member) and not (is_enum and _is_enum_internal(name, member)):
                    self.w(f"member:{name}")
                    self.member(member)
            self.annotations(c)

    def member(self, m: Any) -> None:
        if isinstance(m, (staticmethod, classmethod)):
            self.obj(m.__func__)
        elif isinstance(m, property):
            for part in (m.fget, m.fset, m.fdel):
                self.obj(part)
        elif isinstance(m, functools.cached_property):
            self.obj(m.func)
        elif isinstance(m, functools.partialmethod):
            self.obj(m.func)
            self.obj((m.args, m.keywords))
        elif (
            isinstance(m, (*CONST_TYPES, *FUNCTION_TYPES, type))
            or type(m) in _CONTAINERS
            or _wrapped(m) is not None
            or is_user_class(type(m))
            or (_is_library_value(m) and library_version(type(m).__module__) is None)
        ):
            self.obj(m)
        else:
            self.w(f"{type(m).__module__}.{type(m).__qualname__}")

    def annotations(self, c: type) -> None:
        for name, note in sorted(_annotations(c).items()):
            self.w(f"annotation:{name}={_ADDRESS.sub('', repr(note))}")
            for found in _classes_in(note):
                self.klass(found)
        for name, field in sorted((vars(c).get("__pydantic_fields__") or {}).items()):
            self.w(f"field:{name}={_ADDRESS.sub('', repr(field))}")


def _wrapped(v: Any) -> Any:
    try:
        inner = getattr(v, "__wrapped__", None)
    except Exception:
        return None
    return inner if inner is not v and callable(inner) else None


def _is_bookkeeping(name: str, member: Any) -> bool:
    if name in _ANNOTATION_MEMBERS or name == "_abc_impl":
        return True
    behaviour = (types.FunctionType, staticmethod, classmethod, property)
    return name.startswith("__") and name.endswith("__") and not isinstance(member, behaviour)


def _is_enum_internal(name: str, member: Any) -> bool:
    return isinstance(member, enum.Enum) or (name.startswith("_") and name.endswith("_"))


def _enum_options(c: Any) -> dict[str, Any]:
    return dict(c.__members__) if issubclass(c, enum.Enum) else {}


def _is_logger(v: Any) -> bool:
    logging = sys.modules.get("logging")
    return logging is not None and isinstance(v, (logging.Logger, logging.LoggerAdapter))


def _is_plain(v: Any, depth: int = 0) -> bool:
    if isinstance(v, CONST_TYPES):
        return True
    if type(v) not in _CONTAINERS or depth > _MAX_DEPTH:
        return False
    if isinstance(v, dict):
        return all(_is_plain(k, depth + 1) and _is_plain(val, depth + 1) for k, val in v.items())
    return all(_is_plain(item, depth + 1) for item in v)


def _is_simple(v: Any) -> bool:
    if isinstance(v, CONST_TYPES):
        return True
    return type(v) in (tuple, list) and len(v) <= 100 and all(isinstance(item, CONST_TYPES) for item in v)


def _is_library_value(v: Any) -> bool:
    t: Any = type(v)
    if t.__eq__ is object.__eq__ or is_user_class(t):
        return False
    return t.__hash__ is not None or t.__module__.split(".")[0] in _ARRAY_LIBRARIES


def _value_or_type(v: Any) -> str:
    try:
        return value_hash(v, with_code=True, files=False)
    except UnhashableArgument:
        return f"type:{type(v).__module__}.{type(v).__qualname__}"


def _annotations(c: type) -> dict[str, Any]:
    try:
        return inspect.get_annotations(c)
    except Exception:
        if sys.version_info >= (3, 14):
            import annotationlib

            return annotationlib.get_annotations(c, format=annotationlib.Format.STRING)
        return {}


def _classes_in(note: Any, depth: int = 0) -> list[type]:
    if isinstance(note, type) and not typing.get_args(note):
        return [note] if is_user_class(note) else []
    if depth > _MAX_DEPTH:
        return []
    return [found for arg in typing.get_args(note) for found in _classes_in(arg, depth + 1)]


def _file_digest(path: Path) -> str:
    try:
        if path.is_dir():
            files = sorted(p for p in path.rglob("*") if p.is_file())
            return value_hash([(p.relative_to(path).as_posix(), _file_digest(p)) for p in files])
        h = hashlib.sha256()
        with path.open("rb") as file:
            while chunk := file.read(1 << 20):
                h.update(chunk)
        return h.hexdigest()
    except OSError as exc:
        return f"unreadable:{type(exc).__name__}"


def _same_file(first: str, second: str) -> bool:
    return Path(first).name == Path(second).name and Path(first).resolve() == Path(second).resolve()


def _read_source(path: str, name: str) -> tuple[str, set[str]]:
    try:
        text = Path(path).read_bytes()
    except OSError:
        return "unreadable", set()
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return hashlib.sha256(text).hexdigest(), set()
    package = name if Path(path).name == "__init__.py" else name.rpartition(".")[0]
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.update(_import_targets(node.module or "", [a.name for a in node.names], node.level, package))
    return hashlib.sha256(ast.dump(tree).encode("utf-8", "surrogatepass")).hexdigest(), imports


def _import_targets(module: str, names: Iterable[str], level: int, package: str | None) -> set[str]:
    if level:
        try:
            module = importlib.util.resolve_name("." * level + module, package or "")
        except (ImportError, ValueError):
            return set()
    submodules = {f"{module}.{name}" for name in names if name != "*"}
    return {module} | {name for name in submodules if user_module_path(name) is not None}


def _imported_modules(f: types.FunctionType) -> set[str]:
    package = f.__globals__.get("__package__")
    found: set[str] = set()
    waiting = [f.__code__]
    while waiting:
        co = waiting.pop()
        waiting.extend(const for const in co.co_consts if isinstance(const, types.CodeType))
        if _IMPORT_NAME not in co.co_code[::2]:
            continue
        steps = list(dis.get_instructions(co))
        for i, step in enumerate(steps):
            if step.opcode == _IMPORT_NAME and i >= 2:
                level, names = steps[i - 2].argval, steps[i - 1].argval
                level = level if isinstance(level, int) else 0
                found |= _import_targets(step.argval, names if isinstance(names, tuple) else (), level, package)
    return found


def _all_names(co: types.CodeType) -> frozenset[str]:
    names = set(co.co_names)
    for const in co.co_consts:
        if isinstance(const, types.CodeType):
            names |= _all_names(const)
    return frozenset(names)


def _string_consts(co: types.CodeType) -> frozenset[str]:
    found: set[str] = set()
    for const in co.co_consts:
        if isinstance(const, types.CodeType):
            found |= _string_consts(const)
        elif isinstance(const, str) and len(const) <= 200 and _IDENTIFIER.match(const):
            found.add(const)
    return frozenset(found)
