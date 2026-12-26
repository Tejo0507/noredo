from __future__ import annotations

import collections
import random
import subprocess
import sys
import time

import pytest

SCRIPT = """
import os, sys, time
from noredo import remaining

log = os.open("ran.txt", os.O_CREAT | os.O_APPEND | os.O_WRONLY)

def work(n):
    os.write(log, f"{n}\\n".encode())
    time.sleep(0.001)
    return n * n

if __name__ == "__main__":
    print("ready", flush=True)
    items = remaining(range(400), key="job", quiet=True)
    total = sum(square for _, square in items.map(work, workers=int(sys.argv[1])))
    print(total, flush=True)
"""


@pytest.mark.parametrize("workers", [1, 4])
def test_kills_at_random_moments_never_lose_or_corrupt_anything(project, workers):
    project.write("main.py", SCRIPT)
    kills = 0
    for _ in range(6):
        proc = subprocess.Popen(
            [sys.executable, "main.py", str(workers)],
            cwd=project.root,
            stdout=subprocess.PIPE,
            text=True,
            env=project.environment(),
        )
        with proc:
            assert proc.stdout.readline() == "ready\n"
            time.sleep(random.uniform(0.0, 0.15))
            proc.kill()
        kills += 1
    out = project.run(args=(str(workers),)).stdout.split()
    assert out == ["ready", str(sum(n * n for n in range(400)))]
    ran = collections.Counter(map(int, (project.root / "ran.txt").read_text().split()))
    assert set(ran) == set(range(400))
    assert sum(ran.values()) - 400 <= kills * workers
    before = sum(ran.values())
    assert project.run(args=(str(workers),)).stdout.split() == out
    assert len((project.root / "ran.txt").read_text().split()) == before
