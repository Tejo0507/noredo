from __future__ import annotations

import dataclasses
import datetime
import enum
import functools
import json
import os
import subprocess
import sys
import threading
from pathlib import Path, PurePosixPath

import pytest
from conftest import SRC
from hypothesis import given, settings
from hypothesis import strategies as st

from noredo import _store, freshcache, remaining
from noredo._values import UnhashableArgument, is_secret, value_hash

plain = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text() | st.binary(),
    lambda inner: (
        st.lists(inner, max_size=4)
        | st.tuples(inner, inner)
        | st.dictionaries(st.text(max_size=5) | st.integers(), inner, max_size=4)
        | st.frozensets(st.integers() | st.text(max_size=5), max_size=4)
    ),
    max_leaves=12,
)


def same_kind(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        pairs = {(type(k), k): v for k, v in b.items()}
        return len(a) == len(b) and all((type(k), k) in pairs and same_kind(v, pairs[type(k), k]) for k, v in a.items())
    if isinstance(a, (list, tuple)):
        return len(a) == len(b) and all(map(same_kind, a, b))
    if isinstance(a, frozenset):
        return {(type(x), x) for x in a} == {(type(x), x) for x in b}
    return repr(a) == repr(b)


@settings(max_examples=300, deadline=None)
@given(plain, plain)
def test_hashes_agree_exactly_when_values_do(a, b):
    assert (value_hash(a) == value_hash(b)) == same_kind(a, b)


@settings(max_examples=100, deadline=None)
@given(st.dictionaries(st.text(max_size=5), plain, min_size=2, max_size=6))
def test_dict_order_never_matters(value):
    assert value_hash(value) == value_hash(dict(reversed(value.items())))


class Record:
    def __init__(self, **values):
        self.__dict__.update(values)


class Color(enum.Enum):
    RED = 1
    BLUE = 2


OBJECTS = """
import datetime, decimal, json, uuid
from noredo._values import value_hash
class R:
    def __init__(self, **v): self.__dict__.update(v)
text = "".join(["ab", "cd"])
print(json.dumps([value_hash(v) for v in (
    R(tags={"x", "y", "z", "w"}), R(a="abcd", b="abcd"), R(a=text, b="abcd"),
    datetime.datetime(2024, 1, 1), decimal.Decimal("1.50"), uuid.UUID(int=7), {R(n=1).n: R(m={"q", "r"})},
)]))
"""


def test_objects_hash_the_same_in_every_process():
    seen = set()
    for seed in ("1", "2"):
        env = {**os.environ, "PYTHONPATH": SRC, "PYTHONHASHSEED": seed}
        seen.add(subprocess.run([sys.executable, "-c", OBJECTS], env=env, capture_output=True, text=True).stdout)
    assert len(seen) == 1
    hashes = json.loads(seen.pop())
    assert hashes[1] == hashes[2]
    assert len(set(hashes)) == len(hashes) - 1


def test_objects_that_point_at_each_other():
    def family(name):
        parent, child = Record(name=name), Record(name="child")
        parent.child, child.parent = child, parent
        return parent

    assert value_hash(family("a")) == value_hash(family("a"))
    assert value_hash(family("a")) != value_hash(family("b"))


def test_heavily_shared_objects_are_hashed_once():
    node = Record(n=0)
    for n in range(60):
        node = Record(n=n, left=node, right=node)
    assert value_hash(node) == value_hash(node)


def test_neighbouring_paths_do_not_run_together():
    first = [PurePosixPath("a"), PurePosixPath("bpath:c")]
    second = [PurePosixPath("apath:b"), PurePosixPath("c")]
    assert value_hash(first) != value_hash(second)


def test_container_subclasses_count_their_contents():
    class Settings(dict):
        pass

    first, second = Settings(a=1), Settings(a=2)
    first.lock = second.lock = threading.Lock()
    assert value_hash(first) != value_hash(second)


def test_a_cached_property_that_was_read_does_not_change_its_object():
    class Doc:
        def __init__(self, text):
            self.text = text

        @functools.cached_property
        def words(self):
            return self.text.split()

    used = Doc("a b")
    assert used.words
    assert value_hash(used) == value_hash(Doc("a b"))


def test_enum_members_and_dates_are_told_apart():
    values = [Color.RED, Color.BLUE, datetime.date(2024, 1, 1), datetime.date(2024, 1, 2)]
    assert len({value_hash(v) for v in values}) == 4


def test_values_with_no_comparable_content_are_refused():
    with Path(__file__).open() as file:
        for value in (file, (i for i in [1]), threading.Lock()):
            with pytest.raises(UnhashableArgument):
                value_hash(value)


def test_slots_are_read_without_running_the_object_s_own_code():
    class Lazy:
        __slots__ = ("lock", "name", "unset")

        def __init__(self, name):
            self.name = name
            self.lock = threading.Lock()

        def __getattr__(self, name):
            raise TypeError(f"no {name} yet")

    assert value_hash(Lazy("a")) == value_hash(Lazy("a"))
    assert value_hash(Lazy("a")) != value_hash(Lazy("b"))


@pytest.mark.parametrize(
    "name",
    ["api_key", "apiKey", "API_KEY", "password", "db_password", "token", "access_token", "client_secret", "secret_key"],
)
def test_names_treated_as_secrets(name):
    assert is_secret(name, "value")


@pytest.mark.parametrize(
    "name", ["max_tokens", "sort_key", "key", "primary_key", "author", "eos_token", "tokenizer", "monkey", "keys"]
)
def test_names_not_treated_as_secrets(name):
    assert not is_secret(name, "value")


def test_only_text_can_be_a_secret():
    assert not is_secret("token", 5)


def test_arguments_with_different_credentials_never_share_a_result():
    class Session:
        def __init__(self, token):
            self.token = token
            self.lock = threading.Lock()

    @freshcache
    def profile(session):
        return f"profile of {session.token}"

    assert profile(Session("alice")) == "profile of alice"
    assert profile(Session("bob")) == "profile of bob"


def test_lambdas_are_separate_items():
    ran = []
    remaining([lambda: ran.append(1), lambda: ran.append(2)], key="tasks").run(lambda task: task())
    assert ran == [1, 2]


def test_progress_saved_by_an_earlier_version_still_counts():
    @dataclasses.dataclass
    class Job:
        n: int

    items = [datetime.date(2024, 1, 1), Color.RED, Job(1), PurePosixPath("a"), "text", datetime.date(2024, 1, 2)]
    conn = _store.connect()
    for item in items[:-1]:
        _store.mark(conn, "old", value_hash(item, legacy=True)[:32], "done", None, None)
    conn.execute("INSERT INTO legacy_jobs VALUES ('old')")
    assert len(remaining(items, key="old")) == 1
    assert list(remaining(items, key="old")) == items[-1:]
