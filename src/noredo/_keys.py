from __future__ import annotations

import dis
import linecache
import os
import types
from pathlib import Path

from . import _store
from ._code import code_text_hash

_NAME = "remaining"


def default_key(frame: types.FrameType, home: Path) -> tuple[str, str]:
    code = frame.f_code
    position = _position(frame)
    suffix = f":{code.co_name}" + (f"#{position + 1}" if position else "")
    if code.co_filename.startswith("<") or "ipykernel" in code.co_filename:
        _store.warn_once(
            f"unnamed:{code.co_filename}",
            "this loop has no name, so editing the code around it starts it over. Pass key=... to keep its progress.",
        )
        return f"interactive-{code_text_hash(code)[:8]}{suffix}", ""
    path = _file_of(frame)
    root = _store.project_root(path.parent)
    base = root if root.resolve() == home.parent else root.parent
    return path.relative_to(base).with_suffix("").as_posix() + suffix, path.stem + suffix


def _file_of(frame: types.FrameType) -> Path:
    written, loaded = frame.f_code.co_filename, frame.f_globals.get("__file__")
    if isinstance(loaded, str) and Path(loaded).name == Path(written).name:
        written = loaded
    return Path(os.path.abspath(written))


def _position(frame: types.FrameType) -> int:
    code = frame.f_code
    names = {_NAME} | {name for name, value in frame.f_globals.items() if _is_remaining(value)}
    return max(0, _uses_before_twins(code, names) + _uses(code, names, frame.f_lasti) - 1)


def _is_remaining(value: object) -> bool:
    return isinstance(value, type) and value.__name__ == _NAME and value.__module__ == "noredo._loop"


def _uses(code: types.CodeType, names: set[str], before: int | None = None) -> int:
    count = 0
    for step in dis.get_instructions(code):
        if before is not None and step.offset >= before:
            break
        if step.opname.startswith("LOAD") and step.opname != "LOAD_CONST":
            loaded = step.argval if isinstance(step.argval, tuple) else (step.argval,)
            count += sum(name in names for name in loaded if isinstance(name, str))
    return count


def _uses_before_twins(code: types.CodeType, names: set[str]) -> int:
    if code.co_name == "<module>":
        return 0
    try:
        module = compile("".join(linecache.getlines(code.co_filename)), code.co_filename, "exec", dont_inherit=True)
    except (SyntaxError, ValueError):
        return 0
    return sum(_uses(twin, names) for twin in _twins(module, code))


def _twins(module: types.CodeType, code: types.CodeType) -> list[types.CodeType]:
    found = []
    waiting = [module]
    while waiting:
        for const in waiting.pop().co_consts:
            if isinstance(const, types.CodeType):
                waiting.append(const)
                if const.co_name == code.co_name and const.co_firstlineno < code.co_firstlineno:
                    found.append(const)
    return found
