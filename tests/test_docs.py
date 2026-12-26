from __future__ import annotations

import re
from pathlib import Path

import pytest

import noredo
from noredo.__main__ import _parser

ROOT = Path(__file__).resolve().parents[1]
PAGES = [
    ROOT / "README.md",
    *sorted((ROOT / "docs").glob("*.md")),
    ROOT / "CONTRIBUTING.md",
    ROOT / "SECURITY.md",
    ROOT / "CODE_OF_CONDUCT.md",
]
OWN = "https://github.com/Tejo0507/noredo/blob/main/"

pytestmark = pytest.mark.skipif(not (ROOT / "docs").exists(), reason="the docs aren't in the source archive")


def anchors(page):
    prose = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.DOTALL)
    titles = re.findall(r"^#+ (.+)$", prose, flags=re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for title in titles}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_links_between_pages_lead_somewhere(page):
    for link in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
        link = link.removeprefix(OWN) if link.startswith(OWN) else link
        if re.match(r"\w+:", link):
            continue
        path, _, anchor = link.partition("#")
        base = ROOT if page.name == "README.md" else page.parent
        target = (base / path).resolve() if path else page
        assert target.exists(), link
        assert not anchor or anchor in anchors(target), link


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_python_examples_are_valid(page):
    for block in re.findall(r"^( *)```python\n(.*?)^ *```", page.read_text(encoding="utf-8"), re.DOTALL | re.MULTILINE):
        indent, code = block
        code = "\n".join(line.removeprefix(indent) for line in code.splitlines())
        if "*," in code or code.startswith("@freshcache(ignore=()"):
            continue
        wrapped = "async def page():\n" + "\n".join(f"    {line}" for line in code.splitlines())
        compile(wrapped, page.name, "exec")


def test_every_command_and_option_is_documented():
    text = (ROOT / "docs" / "command-line.md").read_text(encoding="utf-8")
    commands = next(action for action in _parser()._actions if action.dest == "cmd").choices
    for name, command in commands.items():
        assert f"noredo {name}" in text
        for action in command._actions:
            for option in action.option_strings:
                assert option in ("-h", "--help") or option in text, (name, option)


def test_the_changelog_has_the_current_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## {re.escape(noredo.__version__)}( |$)", text, flags=re.MULTILINE)
