from __future__ import annotations

import argparse
import itertools
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

IMPORT = "import time; t = time.perf_counter(); import noredo; print(time.perf_counter() - t)"


def each(action: Callable[[], object], count: int, rounds: int = 5) -> float:
    times = []
    for _ in range(rounds):
        began = time.perf_counter()
        action()
        times.append((time.perf_counter() - began) / count)
    return statistics.median(times) * 1e6


def import_time(rounds: int = 7) -> float:
    runs = [subprocess.run([sys.executable, "-c", IMPORT], capture_output=True, text=True) for _ in range(rounds)]
    return statistics.median(float(run.stdout) for run in runs) * 1e3


def measure() -> dict[str, tuple[float, str]]:
    from noredo import freshcache, remaining

    found: dict[str, tuple[float, str]] = {"import noredo": (import_time(), "ms")}
    fresh = (f"job {n}" for n in itertools.count())
    count = 2000

    def loop(key: str) -> None:
        for _ in remaining(range(count), key=key, quiet=True):
            pass

    def run(workers: int) -> None:
        remaining(range(count), key=next(fresh), quiet=True).run(abs, workers=workers)

    found["loop: record one item"] = (each(lambda: loop(next(fresh)), count), "us")
    loop("finished")
    found["loop: skip one finished item"] = (each(lambda: loop("finished"), count), "us")
    found["run(): record one item"] = (each(lambda: run(1), count), "us")
    found["run(workers=8): record one item"] = (each(lambda: run(8), count), "us")

    if hasattr(remaining, "map"):

        def mapped(key: str) -> None:
            for _ in remaining(range(count), key=key, quiet=True).map(abs):
                pass

        found["map(): compute and save one result"] = (each(lambda: mapped(next(fresh)), count), "us")
        mapped("mapped")
        found["map(): load one saved result"] = (each(lambda: mapped("mapped"), count), "us")

    @freshcache
    def cached(x: int) -> int:
        return x

    def call(numbers: range) -> None:
        for number in numbers:
            cached(number)

    call(range(count))
    found["@freshcache: hit"] = (each(lambda: call(range(count)), count), "us")
    batches = (range(n, n + count) for n in itertools.count(10**6, count))
    found["@freshcache: miss and save"] = (each(lambda: call(next(batches)), count), "us")
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure what noredo adds to each item and each cached call.")
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args()
    folder = Path(tempfile.mkdtemp(prefix="noredo-bench-"))
    os.environ.update(NOREDO_DIR=str(folder / "state"), NOREDO_KEY="benchmark")
    try:
        found = measure()
    finally:
        import atexit

        atexit.register(shutil.rmtree, folder, ignore_errors=True)
    if options.json:
        print(json.dumps({name: value for name, (value, _) in found.items()}, indent=2))
        return
    import noredo

    print(f"noredo {noredo.__version__}, Python {platform.python_version()}, {platform.platform()}\n")
    for name, (value, unit) in found.items():
        print(f"{name:<38}{value:>10.1f} {unit}")


if __name__ == "__main__":
    main()
