from __future__ import annotations

import gzip
import re
import sqlite3
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "docs" / "recipes.md"

pytestmark = pytest.mark.skipif(not PAGE.exists(), reason="the docs aren't in the source archive")

FAKE_REQUESTS = """
class ConnectionError(OSError): ...
class Timeout(OSError): ...

class Reply:
    text = "page"
    def raise_for_status(self): ...

def get(url, timeout):
    with open("calls.txt", "a") as log:
        log.write(url + "\\n")
    return Reply()
"""

FAKE_OPENAI = """
from types import SimpleNamespace as Reply

class RateLimitError(Exception): ...

def note(what):
    with open("calls.txt", "a") as log:
        log.write(what.replace("\\n", " ") + "\\n")

class Completions:
    def create(self, model, messages):
        note(messages[0]["content"])
        return Reply(choices=[Reply(message=Reply(content="positive"))])

class Embeddings:
    def create(self, input, model):
        note(f"{model} {input}")
        return Reply(data=[Reply(embedding=[1.0, 2.0])])

class OpenAI:
    def __init__(self):
        self.chat = Reply(completions=Completions())
        self.embeddings = Embeddings()
"""


def recipe(title):
    section = PAGE.read_text(encoding="utf-8").split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]
    return re.findall(r"```python\n(.*?)```", section, flags=re.DOTALL)


def calls(project):
    log = project.root / "calls.txt"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_the_scraper_fetches_each_page_once(project):
    project.write("requests.py", FAKE_REQUESTS)
    project.write("main.py", recipe("Resume a web scraper after a crash")[0])
    project.write("urls.txt", "http://a\nhttp://b\n")
    first = project.run().stdout
    project.write("urls.txt", "http://a\nhttp://b\nhttp://c\n")
    again = project.run().stdout
    assert first == "http://a 4\nhttp://b 4\n"
    assert again == first + "http://c 4\n"
    assert calls(project) == 3


def test_the_llm_batch_pays_once_for_each_answer(project):
    project.write("openai.py", FAKE_OPENAI)
    project.write("main.py", recipe("Run a large LLM batch without paying twice")[0])
    project.write("reviews.txt", "great\nlovely\n")
    outputs = [project.run().stdout for _ in range(2)]
    assert outputs == ["positive great\npositive lovely\n"] * 2
    assert calls(project) == 2


def test_embeddings_are_recomputed_for_the_changes_the_page_names(project):
    code = recipe("Recompute embeddings only when something changed")[0]
    project.write("openai.py", FAKE_OPENAI)
    project.write("documents.txt", "one\ntwo\n")
    counts = []
    for version in (
        code,
        code,
        code + "\nprint(len(vectors))\n",
        code.replace("text-embedding-3-small", "text-embedding-3-large"),
        code.replace("text.split()", "text.lower().split()"),
    ):
        project.write("main.py", version)
        project.run()
        counts.append(calls(project))
    assert counts == [2, 2, 2, 4, 6]


def test_files_are_converted_once_until_they_change(project):
    logs = project.root / "logs"
    logs.mkdir()
    for name in "ab":
        (logs / f"{name}.log").write_text(name)
    project.write("main.py", recipe("Convert a folder of files on all cores")[0])
    assert "2 done, 0 skipped" in project.run().stdout
    (logs / "a.log").write_text("edited")
    assert "1 done, 1 skipped" in project.run().stdout
    assert gzip.decompress((logs / "a.gz").read_bytes()) == b"edited"


def test_rows_are_imported_once(project):
    project.write("main.py", recipe("Import rows into a database")[0])
    project.write("orders.csv", "id,total\n1,5\n2,7\n")
    project.run()
    project.write("orders.csv", "id,total\n1,5\n2,7\n3,9\n")
    assert "skipped 2 finished items" in project.run().stderr
    with sqlite3.connect(project.root / "shop.db") as db:
        rows = db.execute("SELECT id, total FROM orders ORDER BY id").fetchall()
    db.close()
    assert rows == [("1", 5.0), ("2", 7.0), ("3", 9.0)]


def test_progress_moves_over_from_a_hand_written_list(project):
    _, loop, move = recipe("Replace a hand-written list of finished items")
    start = "from noredo import remaining\nurls = ['a', 'b', 'c']\nwork = print\n"
    project.write("done.txt", "a\nb\n")
    project.write("move.py", start + move)
    project.write("main.py", start + loop)
    project.run("move.py")
    assert project.run().stdout == "c\n"


def test_the_joblib_recipe_keeps_its_ignored_argument(project):
    after = recipe("Move from joblib.Memory")[1]
    project.write(
        "main.py",
        after
        + """
class Session:
    def get(self, url):
        print("fetched")
        self.text = url
        return self

parse = str.upper
print(load("a", Session()), load("a", Session()))
""",
    )
    assert project.run().stdout == "fetched\nA A\n"
