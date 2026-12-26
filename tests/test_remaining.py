from __future__ import annotations

from pathlib import Path

import pytest

import noredo
from noredo import remaining


def test_rerun_skips_finished_items(capsys):
    seen = []
    for x in remaining(range(5), key="job"):
        seen.append(x)
    assert seen == [0, 1, 2, 3, 4]

    again = list(remaining(range(5), key="job"))
    assert again == []
    assert "already finished" in capsys.readouterr().err


def test_exception_in_body_leaves_that_item_unfinished(capsys):
    processed = []
    with pytest.raises(RuntimeError):
        for x in remaining(range(10), key="job"):
            if x == 4:
                raise RuntimeError("boom")
            processed.append(x)
    assert processed == [0, 1, 2, 3]

    rest = list(remaining(range(10), key="job"))
    assert rest == [4, 5, 6, 7, 8, 9]
    assert "skipped 4 finished items" in capsys.readouterr().err


def test_break_does_not_mark_the_current_item():
    for x in remaining("abcdef", key="job"):
        if x == "c":
            break
    assert list(remaining("abcdef", key="job")) == ["c", "d", "e", "f"]


def test_new_items_added_later_are_picked_up():
    list(remaining([1, 2, 3], key="job"))
    assert list(remaining([1, 2, 3, 4, 5], key="job")) == [4, 5]


def test_jobs_are_separate():
    list(remaining([1, 2], key="a"))
    assert list(remaining([1, 2], key="b")) == [1, 2]


def test_len_counts_remaining_work_for_tqdm():
    items = list(range(10))
    with pytest.raises(KeyError):
        for x in remaining(items, key="job"):
            if x == 3:
                raise KeyError
    tracker = remaining(items, key="job")
    assert len(tracker) == 7
    assert list(tracker) == [3, 4, 5, 6, 7, 8, 9]


def test_len_refuses_one_shot_iterators():
    with pytest.raises(TypeError):
        len(remaining(iter([1, 2]), key="job"))


def test_custom_id_for_unhashable_items():
    rows = [{"url": "a", "conn": object()}, {"url": "b", "conn": object()}]
    for row in remaining(rows, key="job", id=lambda r: r["url"]):
        if row["url"] == "b":
            break
    fresh = [{"url": "a", "conn": object()}, {"url": "b", "conn": object()}]
    assert [r["url"] for r in remaining(fresh, key="job", id=lambda r: r["url"])] == ["b"]


def test_dict_items_with_different_key_order_are_the_same_item():
    list(remaining([{"a": 1, "b": 2}], key="job"))
    assert list(remaining([{"b": 2, "a": 1}], key="job")) == []


def test_default_key_is_the_calling_function():
    results = []
    for _ in range(2):
        results.append(list(remaining([1, 2])))
    assert results == [[1, 2], []]


def test_each_call_site_in_a_function_gets_its_own_default_key():
    first = remaining([1, 2])
    second = remaining([1, 2])
    folder = Path(__file__).resolve().parents[1].name
    assert first.key == f"{folder}/tests/test_remaining:test_each_call_site_in_a_function_gets_its_own_default_key"
    assert second.key == first.key + "#2"
    list(first)
    assert list(second) == [1, 2]


def test_reset_starts_over():
    list(remaining([1, 2], key="job"))
    assert noredo.reset("job") == 2
    assert list(remaining([1, 2], key="job")) == [1, 2]


def test_run_skips_failures_and_retries_them_next_time():
    broken = {3}

    def work(x):
        if x in broken:
            raise ValueError(f"bad {x}")

    first = remaining(range(6), key="job", quiet=True).run(work, errors="skip")
    assert first.done == 5
    assert [item for item, _ in first.failed] == [3]
    assert not first.ok

    broken.clear()
    second = remaining(range(6), key="job", quiet=True).run(work, errors="skip")
    assert second.done == 1
    assert second.skipped == 5
    assert second.ok


def test_run_raise_mode_stops_and_resumes_at_failure():
    calls = []

    def work(x):
        calls.append(x)
        if x == 2 and calls.count(2) == 1:
            raise ValueError

    with pytest.raises(ValueError):
        remaining(range(5), key="job", quiet=True).run(work)
    assert calls == [0, 1, 2]
    result = remaining(range(5), key="job", quiet=True).run(work)
    assert result.done == 3
    assert calls == [0, 1, 2, 2, 3, 4]


def test_run_retries_flaky_items():
    attempts = {"n": 0}

    def flaky(x):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ConnectionError

    result = remaining(["only"], key="job").run(flaky, retries=2, delay=0)
    assert result.done == 1
    assert attempts["n"] == 3


def test_survives_hard_kill(project):
    project.write(
        "main.py",
        """
        import os, sys
        from noredo import remaining
        for i in remaining(range(10), key="hard"):
            print(i, flush=True)
            if i == 6 and not os.path.exists("killed-once"):
                open("killed-once", "w").close()
                os._exit(9)
        """,
    )
    first = project.run(check=False)
    assert first.returncode == 9
    assert first.stdout.split() == ["0", "1", "2", "3", "4", "5", "6"]
    second = project.run()
    assert second.stdout.split() == ["6", "7", "8", "9"]
    assert "skipped 6 finished items" in second.stderr


def test_status_cli_lists_jobs_and_failures(capsys):
    from noredo.__main__ import main

    remaining([1, 0, 2], key="divide", quiet=True).run(lambda x: 1 / x, errors="skip")
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "divide" in out
    assert "2 done, 1 failed" in out
    assert "ZeroDivisionError" in out
    assert main(["reset", "divide"]) == 0
    assert "Forgot 3 items." in capsys.readouterr().out


def test_status_json_cli(capsys):
    import json

    from noredo import __version__, freshcache
    from noredo.__main__ import main

    @freshcache
    def double(x):
        return x * 2

    assert double(3) == 6
    remaining([1, 0, 2], key="json_job", quiet=True).run(lambda x: 1 / x, errors="skip")

    assert main(["status", "--json"]) == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["version"] == __version__
    assert "state" in data
    assert len(data["jobs"]) == 1
    assert data["jobs"][0]["key"] == "json_job"
    assert data["jobs"][0]["done"] == 2
    assert data["jobs"][0]["failed"] == 1
    assert len(data["jobs"][0]["failures"]) == 1
    assert len(data["cache"]) == 1
    assert data["cache"][0]["results"] == 1
    assert data["cache"][0]["code_versions"] == 1


@pytest.mark.parametrize("where", ["before", "after"])
def test_dir_option_works_before_or_after_the_command(tmp_path, capsys, where):
    from noredo.__main__ import main

    other = tmp_path / "elsewhere"
    remaining([1, 2], key="placed", quiet=True, dir=other).run(lambda x: x)
    argv = ["--dir", str(other), "status"] if where == "before" else ["status", "--dir", str(other)]
    assert main(argv) == 0
    out = capsys.readouterr().out
    assert "placed" in out
    assert "elsewhere" in out
