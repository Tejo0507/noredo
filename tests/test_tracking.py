from __future__ import annotations

import dataclasses
import threading

from noredo import _cache, freshcache, remaining
from noredo._code import code_hash
from noredo._values import value_hash


def computed(proc) -> bool:
    return "COMPUTED" in proc.stdout


def edit(project, name, old, new):
    text = (project.root / name).read_text()
    assert old in text
    project.write(name, text.replace(old, new))


def test_methods_of_an_argument_object_count(project):
    project.write(
        "scoring.py",
        """
        class Scorer:
            def score(self, x):
                return x + 1
        """,
    )
    project.write(
        "main.py",
        """
        from noredo import freshcache
        from scoring import Scorer

        @freshcache
        def go(scorer, x):
            print("COMPUTED", flush=True)
            return scorer.score(x)

        print(go(Scorer(), 1))
        """,
    )
    assert computed(project.run())
    assert not computed(project.run())
    edit(project, "scoring.py", "x + 1", "x + 2")
    proc = project.run()
    assert computed(proc)
    assert proc.stdout.split()[-1] == "3"


def test_cached_method_counts_self_state_and_class_code(project):
    project.write(
        "main.py",
        """
        import threading
        from noredo import freshcache

        class Model:
            def __init__(self, temperature):
                self.temperature = temperature
                self.lock = threading.Lock()

            @freshcache
            def answer(self, q):
                print("COMPUTED", flush=True)
                return f"{q}@{self.temperature}"

        print(Model(0.1).answer("hi"))
        print(Model(0.1).answer("hi"))
        print(Model(0.9).answer("hi"))
        """,
    )
    proc = project.run()
    assert proc.stdout.count("COMPUTED") == 2
    assert not computed(project.run())


def test_getattr_and_globals_lookups_by_name_count(project):
    project.write(
        "helpers.py",
        """
        def clean(s):
            return s.strip()
        """,
    )
    project.write(
        "main.py",
        """
        import helpers
        from noredo import freshcache

        def shout(s):
            return s.upper()

        @freshcache
        def go(s):
            print("COMPUTED", flush=True)
            return getattr(helpers, "clean")(s) + globals()["shout"](s)

        print(go(" a "))
        """,
    )
    project.run()
    assert not computed(project.run())
    edit(project, "helpers.py", "s.strip()", "s.strip() * 2")
    assert computed(project.run())
    edit(project, "main.py", "s.upper()", "s.upper() + '!'")
    assert computed(project.run())


def test_modules_imported_by_name_count(project):
    (project.root / "plugins").mkdir()
    project.write("plugins/__init__.py", "")
    project.write(
        "plugins/fast.py",
        """
        def run(x):
            return x * 2
        """,
    )
    project.write(
        "main.py",
        """
        import importlib
        from noredo import freshcache

        @freshcache
        def go(x):
            print("COMPUTED", flush=True)
            return importlib.import_module("plugins.fast").run(x)

        print(go(2))
        """,
    )
    project.run()
    assert not computed(project.run())
    edit(project, "plugins/fast.py", "x * 2", "x * 3")
    proc = project.run()
    assert computed(proc)
    assert proc.stdout.split()[-1] == "6"


def test_depends_adds_whole_modules_and_files(project):
    project.write(
        "rules.py",
        """
        def unrelated():
            return 1
        """,
    )
    (project.root / "prompt.txt").write_text("v1")
    project.write(
        "main.py",
        """
        from pathlib import Path
        import rules
        from noredo import freshcache

        @freshcache(depends=[rules, Path("prompt.txt")])
        def go(x):
            print("COMPUTED", flush=True)
            return x

        print(go(1))
        """,
    )
    project.run()
    assert not computed(project.run())
    edit(project, "rules.py", "return 1", "return 2")
    assert computed(project.run())
    assert not computed(project.run())
    (project.root / "prompt.txt").write_text("version two")
    assert computed(project.run())


def test_client_settings_count_but_secrets_and_locks_do_not(project):
    project.write(
        "main.py",
        """
        import threading
        from noredo import freshcache

        class Client:
            def __init__(self, model, api_key):
                self.model = model
                self.api_key = api_key
                self._lock = threading.Lock()

            def complete(self, prompt):
                return f"{self.model}:{prompt}"

        client = Client(model="small", api_key="sk-1")

        @freshcache
        def ask(prompt):
            print("COMPUTED", flush=True)
            return client.complete(prompt)

        print(ask("hi"))
        """,
    )
    project.run()
    assert not computed(project.run())
    edit(project, "main.py", 'api_key="sk-1"', 'api_key="sk-2"')
    assert not computed(project.run())
    edit(project, "main.py", 'model="small"', 'model="large"')
    proc = project.run()
    assert computed(proc)
    assert "large:hi" in proc.stdout


def test_config_dicts_count(project):
    project.write(
        "main.py",
        """
        from noredo import freshcache

        CONFIG = {"model": "small", "temperature": 0.2}

        @freshcache
        def go(x):
            print("COMPUTED", flush=True)
            return (x, CONFIG["model"])

        print(go(1))
        """,
    )
    project.run()
    assert not computed(project.run())
    edit(project, "main.py", '"temperature": 0.2', '"temperature": 0.7')
    assert computed(project.run())


def test_dispatch_tables_that_refer_back_do_not_recurse_forever():
    def handle_a():
        return HANDLERS["b"]()

    def handle_b():
        return HANDLERS["a"]

    HANDLERS = {"a": handle_a, "b": handle_b}

    @freshcache
    def dispatch(name):
        return HANDLERS[name].__name__

    assert dispatch("a") == "handle_a"
    assert dispatch("a") == "handle_a"


def test_loop_items_do_not_change_when_their_class_code_changes():
    @dataclasses.dataclass
    class Job:
        url: str

    before = value_hash(Job("a"))
    Job.describe = lambda self: self.url
    assert value_hash(Job("a")) == before
    assert value_hash(Job("a"), with_code=True) != value_hash(Job("a"))
    list(remaining([Job("a"), Job("b")], key="jobs"))
    assert list(remaining([Job("a"), Job("b")], key="jobs")) == []


def test_unpicklable_arguments_fall_back_to_their_state():
    calls = []

    class Session:
        def __init__(self, region):
            self.region = region
            self.lock = threading.Lock()

    @freshcache
    def fetch(session, path):
        calls.append(path)
        return f"{session.region}{path}"

    assert fetch(Session("eu"), "/a") == "eu/a"
    assert fetch(Session("eu"), "/a") == "eu/a"
    assert fetch(Session("us"), "/a") == "us/a"
    assert calls == ["/a", "/a"]


def test_callables_passed_as_arguments_are_keyed_by_their_code():
    calls = []

    @freshcache
    def apply(fn, x):
        calls.append(x)
        return fn(x)

    assert apply(lambda v: v + 1, 1) == 2
    assert apply(lambda v: v + 1, 1) == 2
    assert apply(lambda v: v * 10, 1) == 10
    assert calls == [1, 1]


def test_notebooks_hash_code_once_per_cell(monkeypatch):
    cell = {"n": 1}
    hashes = []
    real = _cache.code_version

    def counting(*args, **kwargs):
        hashes.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(_cache, "is_interactive", lambda: True)
    monkeypatch.setattr(_cache, "notebook_cell", lambda: cell["n"])
    monkeypatch.setattr(_cache, "code_version", counting)

    @freshcache
    def f(x):
        return x

    for i in range(5):
        f(i)
    assert len(hashes) == 1
    cell["n"] = 2
    f(1)
    f(2)
    assert len(hashes) == 2


def test_code_hash_is_stable_within_a_process():
    def helper():
        return 1

    def main():
        return helper()

    assert code_hash(main) == code_hash(main)
