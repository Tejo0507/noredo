from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from conftest import SRC

EDITS = {
    "tuple_of_tuples": ('P = (("a", 1), ("b", 2))\ndef go(): return P[0]', '"a", 1', '"a", 9'),
    "date": ("import datetime\nD = datetime.date(2024, 1, 1)\ndef go(): return str(D)", "2024", "2025"),
    "regex": ('import re\nR = re.compile("a+")\ndef go(): return R.sub("", "aab")', '"a+"', '"b+"'),
    "decimal": ('from decimal import Decimal\nR = Decimal("0.1")\ndef go(): return R', "0.1", "0.2"),
    "path_constant": ('from pathlib import Path\nR = Path("a.txt")\ndef go(): return R', "a.txt", "b.txt"),
    "enum_value": (
        'import enum\nclass M(enum.Enum):\n    FAST = "gpt-4"\ndef go(): return M.FAST.value',
        "gpt-4",
        "gpt-5",
    ),
    "enum_member_constant": (
        "import enum\nclass M(enum.Enum):\n    A = 1\n    B = 2\nUSE = M.A\ndef go(): return USE",
        "USE = M.A",
        "USE = M.B",
    ),
    "setting_named_like_a_secret": (
        'class C:\n    def __init__(s, k): s.sort_key = k\nc = C("name")\ndef go(): return c.sort_key',
        '"name"',
        '"date"',
    ),
    "max_tokens": (
        "class C:\n    def __init__(s, k): s.max_tokens = k\nc = C(100)\ndef go(): return c.max_tokens",
        "C(100)",
        "C(500)",
    ),
    "dict_attribute": (
        'class C:\n    def __init__(s, k): s.opts = k\nc = C({"t": 1})\ndef go(): return c.opts',
        '"t": 1',
        '"t": 2',
    ),
    "nested_list_attribute": (
        'class C:\n    def __init__(s, k): s.opts = k\nc = C([["t", 1]])\ndef go(): return c.opts',
        '"t", 1',
        '"t", 2',
    ),
    "callback_attribute": (
        'class C:\n    def __init__(s): s.h = {"a": lambda x: x + 1}\nc = C()\ndef go(): return c.h["a"](1)',
        "x + 1",
        "x + 2",
    ),
    "class_dict": ('class C:\n    OPTS = {"t": 1}\ndef go(): return C.OPTS', '"t": 1', '"t": 2'),
    "nested_class": ("class C:\n    class I:\n        V = 1\ndef go(): return C.I.V", "V = 1", "V = 2"),
    "lru_cached_method": (
        "import functools\nclass C:\n    @functools.lru_cache\n    def m(s, x): return x + 1\nc = C()\n"
        "def go(): return c.m(1)",
        "x + 1",
        "x + 2",
    ),
    "cached_property": (
        "import functools\nclass C:\n    @functools.cached_property\n    def m(s): return 1\ndef go(): return C().m",
        "return 1",
        "return 2",
    ),
    "library_decorated_method": (
        "import contextlib\nclass C:\n    @contextlib.contextmanager\n    def m(s): yield 1\ndef go(): return C().m()",
        "yield 1",
        "yield 2",
    ),
    "own_decorator": (
        "import functools\ndef d(f):\n    @functools.wraps(f)\n    def w(*a): return f(*a) * 10\n    return w\n"
        "@d\ndef use(x): return x\ndef go(): return use(1)",
        "* 10",
        "* 20",
    ),
    "try_block_extent": (
        "def f(): pass\ndef go():\n"
        "    try:\n        f()\n    except ValueError:\n        return 1\n    f()\n    return 2",
        "        f()\n    except ValueError:\n        return 1\n    f()",
        "        f()\n        f()\n    except ValueError:\n        return 1",
    ),
    "long_list": ("L = [*range(10001), 1]\ndef go(): return L[-1]", "10001), 1", "10001), 2"),
    "dict_holding_a_generator": (
        'G = {"m": "small", "it": (i for i in [])}\ndef go(): return G["m"]',
        "small",
        "large",
    ),
    "schema_annotation": (
        "import typing\nclass S(typing.TypedDict):\n    age: int\ndef go(): return str(S.__annotations__)",
        "age: int",
        "age: str",
    ),
    "nested_schema": (
        "import typing\nclass A(typing.TypedDict):\n    age: int\nclass S(typing.TypedDict):\n    a: list[A]\n"
        "def go(): return S",
        "age: int",
        "age: str",
    ),
    "partial_settings": (
        'import functools\ndef base(k): return k\nuse = functools.partial(base, k={"a": 1})\ndef go(): return use()',
        '"a": 1',
        '"a": 2',
    ),
    "file_a_cached_helper_depends_on": (
        'from pathlib import Path\nfrom noredo import freshcache\nHERE = Path(__file__).with_name("prompt.txt")\n'
        "@freshcache(depends=[HERE])\ndef inner(): return HERE.read_text()\ndef go(): return inner()",
        None,
        None,
    ),
    "helper_imported_inside": ("def go():\n    from inside_helper import clean\n    return clean(1)", None, None),
    "helper_of_a_helper_imported_inside": (
        "def go():\n    from inside_outer import outer\n    return outer(1)",
        None,
        None,
    ),
    "namespace_package": ("import space.mod\ndef go(): return space.mod.f()", None, None),
}

EDITED_FILES = {
    "prompt.txt": ("be brief", "be brief and kind"),
    "inside_helper.py": ("def clean(x): return x + 1\n", "def clean(x): return x + 2\n"),
    "inside_outer.py": ("from inside_deep import deep\ndef outer(x): return deep(x)\n", None),
    "inside_deep.py": ("def deep(x): return x + 1\n", "def deep(x): return x + 2\n"),
    "space/mod.py": ("def f(): return 1\n", "def f(): return 2\n"),
}

STABLE = {
    "set_literal": 'def go(x="a"): return x in {"alpha", "beta", "gamma", "delta"}',
    "set_constant": 'S = {"alpha", "beta", "gamma", "delta"}\ndef go(): return S',
    "logger": 'import logging\nlog = logging.getLogger("a")\nlog.warning("x")\ndef go(): return log.name',
    "annotation_with_an_address": (
        "import typing\nclass Z: pass\nclass S(typing.TypedDict):\n    a: typing.Annotated[int, Z()]\n"
        "def go(): return S"
    ),
    "modules_importing_each_other": "import ring_a, ring_b\ndef go(): return ring_a.ring_b, ring_b.ring_a",
    "helper_imported_inside_with_new_comment": "def go():\n    from commented import f\n    return f()",
    "name_of_its_own_file": 'def go(): return "case_name_of_its_own_file"',
    "a_key_that_rotates": (
        "import os\nclass C:\n    def __init__(s, k): s.api_key = k\nc = C(os.urandom(4).hex())\ndef go(): return c"
    ),
}

STABLE_FILES = {
    "ring_a.py": ("import ring_b\n", None),
    "ring_b.py": ("import ring_a\n", None),
    "commented.py": ("def f(): return 1\n", "\n\n# a new comment\ndef f():\n    return 1\n"),
}

REPORT = """
import importlib, json, sys
from noredo._code import code_hash
print(json.dumps({name: code_hash(importlib.import_module("case_" + name).go) for name in sys.argv[1:]}))
"""


def versions(folder, seed):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([SRC, str(folder)]), "PYTHONHASHSEED": str(seed)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", REPORT, *EDITS, *STABLE],
        cwd=folder,
        env=env,
        capture_output=True,
        text=True,
        timeout=100,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    folder = tmp_path_factory.mktemp("edits")
    (folder / "space").mkdir()
    files = {**EDITED_FILES, **STABLE_FILES}
    for name, (before, _, _) in EDITS.items():
        (folder / f"case_{name}.py").write_text(before)
    for name, code in STABLE.items():
        (folder / f"case_{name}.py").write_text(code)
    for name, (before, _) in files.items():
        (folder / name).write_text(before)
    first, again = versions(folder, 1), versions(folder, 2)
    for name, (before, old, new) in EDITS.items():
        if old is not None:
            assert old in before, name
            (folder / f"case_{name}.py").write_text(before.replace(old, new, 1))
    for name, (_, after) in files.items():
        if after is not None:
            (folder / name).write_text(after)
    return first, again, versions(folder, 3)


@pytest.mark.parametrize("name", EDITS)
def test_an_edit_that_matters_is_noticed(runs, name):
    first, again, edited = runs
    assert first[name] == again[name]
    assert first[name] != edited[name]


@pytest.mark.parametrize("name", STABLE)
def test_nothing_changes_between_runs_without_an_edit(runs, name):
    assert len({run[name] for run in runs}) == 1
