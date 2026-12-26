from __future__ import annotations

from pathlib import Path

import pytest

from noredo.__main__ import main

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def copy(project, name):
    project.write("main.py", (EXAMPLES / name).read_text(encoding="utf-8"))


@pytest.mark.skipif(not EXAMPLES.exists(), reason="the examples aren't in the source archive")
def test_the_resume_example_continues_after_its_crash(project):
    copy(project, "resume.py")
    assert project.run(check=False, args=("--crash",)).returncode == 1
    out = project.run().stdout
    assert "example-pages: 40 done, 60 skipped, 0 failed" in out
    assert "1,890 characters in all 100 pages" in out


@pytest.mark.skipif(not EXAMPLES.exists(), reason="the examples aren't in the source archive")
def test_the_prompts_example_recomputes_only_for_changes_that_matter(project, capsys):
    copy(project, "prompts.py")
    text = (EXAMPLES / "prompts.py").read_text(encoding="utf-8")
    assert "0 from the cache, 3 computed" in project.run().stdout
    assert "3 from the cache, 0 computed" in project.run().stdout
    project.write("main.py", text.replace("from the cache", "out of the cache"))
    assert "3 out of the cache, 0 computed" in project.run().stdout
    project.write("main.py", text.replace("in one line", "in two lines"))
    assert "0 from the cache, 3 computed" in project.run().stdout
    main(["why"])
    assert "main.PROMPT changed" in capsys.readouterr().out
