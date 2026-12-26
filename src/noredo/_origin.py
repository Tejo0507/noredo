from __future__ import annotations

import functools
import importlib.machinery
import importlib.util
import os
import sys
import sysconfig
import types
from pathlib import Path

_PACKAGE_FOLDERS = ("site-packages", "dist-packages")
_MAIN_NAMES = ("__main__", "__mp_main__")
_module_paths: dict[str, str] = {}


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


@functools.lru_cache(maxsize=1)
def _library_dirs() -> tuple[str, ...]:
    found = {sysconfig.get_path(name) for name in ("stdlib", "platstdlib", "purelib", "platlib", "scripts")}
    found.update(path for path in sys.path if Path(path).name in _PACKAGE_FOLDERS)
    found.add(os.path.join(sys.base_prefix, "DLLs"))
    found.add(os.path.dirname(__file__))
    return tuple(_real(path) for path in found if path)


@functools.lru_cache(maxsize=4096)
def is_user_file(filename: str | None) -> bool:
    if not filename:
        return False
    if filename.startswith("<"):
        return not filename.startswith("<frozen")
    path = _real(filename)
    if any(part in _PACKAGE_FOLDERS for part in Path(path).parts):
        return False
    return not any(path == folder or path.startswith(folder + os.sep) for folder in _library_dirs())


def is_user_module(module: types.ModuleType | None) -> bool:
    if module is None:
        return False
    file = getattr(module, "__file__", None)
    if file:
        return is_user_file(file)
    return any(is_user_file(folder) for folder in list(getattr(module, "__path__", ())))


def is_user_function(f: types.FunctionType) -> bool:
    filename = f.__code__.co_filename
    if filename.startswith("<"):
        owner = sys.modules.get(f.__globals__.get("__name__", ""))
        if getattr(owner, "__file__", None) and not is_user_module(owner):
            return False
    return is_user_file(filename)


def is_user_class(c: type) -> bool:
    return c.__module__ in _MAIN_NAMES or is_user_module(sys.modules.get(c.__module__))


def main_name() -> str:
    main = sys.modules.get("__main__")
    spec_name = getattr(getattr(main, "__spec__", None), "name", None)
    if isinstance(spec_name, str) and spec_name not in _MAIN_NAMES:
        return spec_name
    file = getattr(main, "__file__", None)
    return Path(file).stem if file else "__main__"


def public_module(name: str | None) -> str:
    return main_name() if name in _MAIN_NAMES else name or "unknown"


def qualified_name(value: object) -> str:
    name = getattr(value, "__qualname__", None) or getattr(value, "__name__", None) or type(value).__qualname__
    return f"{public_module(getattr(value, '__module__', None))}.{name}"


def is_interactive() -> bool:
    main = sys.modules.get("__main__")
    return main is None or not hasattr(main, "__file__") or "ipykernel" in sys.modules


def notebook_cell() -> int | None:
    get_ipython = getattr(sys.modules.get("IPython"), "get_ipython", None)
    count = getattr(get_ipython() if callable(get_ipython) else None, "execution_count", None)
    return count if isinstance(count, int) else None


def library_version(module_name: str) -> str | None:
    top = module_name.split(".")[0]
    if top in sys.stdlib_module_names or top in sys.builtin_module_names or top == __name__.split(".")[0]:
        return None
    return _installed_version(top)


@functools.lru_cache(maxsize=1024)
def _installed_version(top: str) -> str | None:
    version = vars(sys.modules[top]).get("__version__") if top in sys.modules else None
    if isinstance(version, str):
        return version
    from importlib import metadata

    try:
        return metadata.version(top)
    except (metadata.PackageNotFoundError, ValueError):
        pass
    owners = _package_owners().get(top, [])
    return ",".join(f"{owner} {metadata.version(owner)}" for owner in sorted(set(owners))) or None


@functools.lru_cache(maxsize=1)
def _package_owners() -> dict[str, list[str]]:
    from importlib import metadata

    return dict(metadata.packages_distributions())


def user_module_path(name: str) -> str | None:
    known = _module_paths.get(name)
    if known is not None and os.path.exists(known):
        return known
    origin = getattr(_find_spec(name), "origin", None) or getattr(sys.modules.get(name), "__file__", None)
    if not origin or not origin.endswith(".py") or not is_user_file(origin):
        return None
    _module_paths[name] = str(origin)
    return str(origin)


def _find_spec(name: str) -> importlib.machinery.ModuleSpec | None:
    search: list[str] | None = None
    spec: importlib.machinery.ModuleSpec | None = None
    for part in name.split("."):
        try:
            spec = importlib.machinery.PathFinder.find_spec(part, search)
            if spec is None and search is None:
                spec = importlib.util.find_spec(part)
        except (ImportError, ValueError, AttributeError):
            return None
        if spec is None:
            return None
        search = list(spec.submodule_search_locations or ())
    return spec
