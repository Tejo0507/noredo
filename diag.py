import collections
import os
import random
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

mode, minutes = sys.argv[1], float(sys.argv[2])
CHILD = """
import faulthandler, signal, sys, time
faulthandler.register(signal.SIGUSR1, all_threads=True)
from noredo import remaining

def work(item):
    print("started", item, flush=True)
    time.sleep(0.2)

remaining(range(100), key="job").run(work, workers=3, retries=5, delay=60)
"""
MAP = """
import faulthandler, signal, sys, time
faulthandler.register(signal.SIGUSR1, all_threads=True)
from noredo import remaining

def quick(item):
    return item

def work(item):
    print("started", item, flush=True)
    return item

list(remaining(range(0, 6000, 2), key="job", quiet=True).map(quick, workers=3))
total = 0
while True:
    for item, result in remaining(range(6000), key="job", quiet=True).map(work, workers=3):
        total += result
"""
if mode.endswith("-map"):
    mode, CHILD = mode.removesuffix("-map"), MAP
START = "import coverage; coverage.process_startup()\n"


def once(n):
    folder = tempfile.mkdtemp()
    env = {**os.environ, "NOREDO_DIR": folder + "/s", "NOREDO_KEY": "k"}
    code = CHILD
    if mode != "plain":
        config = folder + "/rc"
        with open(config, "w") as f:
            f.write(f"[run]\nsource = noredo\nparallel = true\ndata_file = {folder}/cov\ncore = {mode}\n")
        env["COVERAGE_PROCESS_START"] = config
        code = START + CHILD
    p = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for _ in range(3):
        p.stdout.readline()
    time.sleep(random.choice([0, random.random() * 0.01, random.random() * 0.3]))
    p.send_signal(signal.SIGINT)
    try:
        out, err = p.communicate(timeout=12)
    except subprocess.TimeoutExpired:
        p.send_signal(signal.SIGUSR1)
        time.sleep(1)
        p.kill()
        out, err = p.communicate()
        return "HANG", out[-300:] + "\n" + err[-6000:]
    if "KeyboardInterrupt" not in err:
        return "no interrupt", err[-3000:]
    return "ok", ""


end = time.monotonic() + minutes * 60
seen = collections.Counter()
shown = 0
with ThreadPoolExecutor(6) as pool:
    while time.monotonic() < end:
        for result, text in pool.map(once, range(30)):
            seen[result] += 1
            if text and shown < 3:
                shown += 1
                print(f"===== {result}\n{text}", flush=True)
print(mode, dict(seen))
