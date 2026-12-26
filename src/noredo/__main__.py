from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
from typing import Any, TextIO

from . import __version__, _duration, _store
from ._why import changes

_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([KMGT]?)B?\s*$", re.IGNORECASE)


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _plural(n: int, word: str) -> str:
    return word if n == 1 else word + "s"


def _bytes(text: str) -> float:
    match = _SIZE.match(text)
    if not match:
        raise argparse.ArgumentTypeError(f"can't read {text!r} as a size; use e.g. 500MB or 2GB")
    return float(match.group(1)) * 1024.0 ** " KMGT".index(match.group(2).upper() or " ")


def _age(text: str) -> float | None:
    try:
        return _duration.seconds(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _say(text: str = "", to: TextIO | None = None) -> None:
    out = to or sys.stdout
    encoding = getattr(out, "encoding", None) or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding), file=out)


def _clean(text: object) -> str:
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in " ".join(str(text).split()))


def _short(text: object, limit: int = 200) -> str:
    cleaned = _clean(text)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 3] + "..."


def _when(seconds: float) -> str:
    return dt.datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")


def _failure_rows(conn: sqlite3.Connection, job: str) -> list[dict[str, Any]]:
    return [
        {"label": label, "attempts": attempts, "error": error} for label, attempts, error in _store.failures(conn, job)
    ]


def status(directory: str | None, *, as_json: bool = False) -> int:
    root = _store.home(directory)
    conn = _store.connect_at(root) if _store.exists(root) else None
    rows = _store.jobs(conn) if conn else []
    saved = _store.result_sizes(conn) if conn else {}
    entries = _store.cache_summary(conn) if conn else []
    if as_json:
        payload = {
            "version": __version__,
            "state": str(root),
            "jobs": [
                {
                    "key": job,
                    "done": done,
                    "failed": failed,
                    "last": dt.datetime.fromtimestamp(updated).isoformat(timespec="seconds"),
                    "result_bytes": saved.get(job, 0),
                    "failures": _failure_rows(conn, job) if conn else [],
                }
                for job, done, failed, updated in rows
            ],
            "cache": [
                {
                    "name": name,
                    "results": count,
                    "bytes": size or 0,
                    "code_versions": versions,
                }
                for name, count, size, versions in entries
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0
    _say(f"noredo {__version__}, state in {root}\n")
    _say("Jobs" if rows else "Jobs: none yet")
    for job, done, failed, updated in rows:
        extra = f", {failed:,} failed" if failed else ""
        size = f", {_human(saved[job])} of results" if job in saved else ""
        _say(f"  {_clean(job):<40} {done:>8,} done{extra}{size}   (last {_when(updated)})")
        for row in _failure_rows(conn, job)[:5] if conn and failed else []:
            _say(f"      failed x{row['attempts']}: {_short(row['label'])}  ->  {_short(row['error'])}")
        if failed > 5:
            _say(f"      ... and {failed - 5:,} more")
    _say("\nCache" if entries else "\nCache: empty")
    for name, count, total, versions in entries:
        code = f"{versions} {_plural(versions, 'code version')}"
        _say(f"  {_clean(name):<40} {count:>8,} {_plural(count, 'result'):<8}{_human(total or 0):>9}  ({code})")
    return 0


def failures(directory: str | None, job: str, *, as_json: bool = False) -> int:
    root = _store.home(directory)
    conn = _store.connect_at(root) if _store.exists(root) else None
    if conn is None or job not in {row[0] for row in _store.jobs(conn)}:
        return _unknown("job", job)
    rows = _failure_rows(conn, job)
    if as_json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        _say(f"No failed items in {_clean(job)}.")
    for row in rows:
        _say(f"{_clean(row['label'])}\n    failed x{row['attempts']}: {_clean(row['error'])}")
    return 0


def why(directory: str | None, name: str | None) -> int:
    root = _store.home(directory)
    found = _store.versions(_store.connect_at(root)) if _store.exists(root) else {}
    if name is not None and name not in found:
        return _unknown("cached function", name)
    if not found:
        _say("No cached functions have run yet.")
    for function, versions in found.items():
        if name not in (None, function):
            continue
        if len(versions) == 1:
            _say(f"{_clean(function)}\n  no changes since it was first seen on {_when(versions[0][0])}")
            continue
        (seen, after), (_, before) = versions[:2]
        _say(f"{_clean(function)}\n  computed again since {_when(seen)}, because:")
        for line in changes(json.loads(before), json.loads(after)):
            _say(f"    {_clean(line)}")
    return 0


def _unknown(kind: str, name: str) -> int:
    _say(f"No {kind} named {name!r}. Run `noredo status` to see what there is.", sys.stderr)
    return 1


def _reset(directory: str | None, job: str | None) -> int:
    root = _store.home(directory)
    n = _store.reset(_store.connect_at(root), job) if _store.exists(root) else 0
    if job is not None and not n:
        _unknown("job", job)
    _say(f"Forgot {n:,} {_plural(n, 'item')}.")
    return 0


def _clear_cache(directory: str | None, name: str | None) -> int:
    root = _store.home(directory)
    n = _store.cache_clear(_store.connect_at(root), name) if _store.exists(root) else 0
    if name is not None and not n:
        return _unknown("cache", name)
    return _deleted(directory, n)


def _prune(directory: str | None, age: float | None, max_bytes: float | None, *, old_code: bool) -> int:
    root = _store.home(directory)
    n = 0
    if _store.exists(root):
        conn = _store.connect_at(root)
        n = _store.cache_prune(conn, older_than=age, old_code=old_code, max_bytes=max_bytes)
    return _deleted(directory, n)


def _deleted(directory: str | None, n: int) -> int:
    root = _store.home(directory)
    freed = not _store.exists(root) or _store.vacuum(_store.connect_at(root))
    _say(f"Deleted {n:,} {_plural(n, 'result')}.")
    if not freed:
        _say("Another program is using the state, so the file will shrink the next time this runs.", sys.stderr)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="noredo", description="Never redo work: inspect and reset noredo state.")
    dir_help = "state folder (default: $NOREDO_DIR, else .noredo at the project root)"
    parser.add_argument("--dir", help=dir_help)
    parser.add_argument("--version", action="version", version=f"noredo {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)
    sub = parser.add_subparsers(dest="cmd")
    p_status = sub.add_parser("status", parents=[common], help="show jobs, failures and cache size")
    p_status.add_argument("--json", action="store_true", dest="as_json", help="output status as JSON")
    p_failures = sub.add_parser("failures", parents=[common], help="show every failed item of a job and its error")
    p_failures.add_argument("job", help="job key as shown by status")
    p_failures.add_argument("--json", action="store_true", dest="as_json", help="output failures as JSON")
    p_why = sub.add_parser("why", parents=[common], help="show which code change made cached results be recomputed")
    p_why.add_argument("name", nargs="?", help="cache name as shown by status; omit to show every function")
    p_reset = sub.add_parser("reset", parents=[common], help="forget a job's progress so it starts over")
    p_reset.add_argument("job", nargs="?", help="job key; omit with --all to reset every job")
    p_reset.add_argument("--all", action="store_true")
    p_clear = sub.add_parser("clear-cache", parents=[common], help="delete cached results")
    p_clear.add_argument("name", nargs="?", help="cache name as shown by status; omit to clear everything")
    p_prune = sub.add_parser(
        "prune", parents=[common], help="delete results for old versions of your code, or by age or total size"
    )
    p_prune.add_argument(
        "--older-than", metavar="AGE", type=_age, help="also delete results older than AGE, e.g. 30d, 12h"
    )
    p_prune.add_argument(
        "--max-size", metavar="SIZE", type=_bytes, help="also delete the oldest results until SIZE is left, e.g. 500MB"
    )
    p_prune.add_argument("--keep-old-code", action="store_true", help="keep results for earlier code versions")
    return parser


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if args.cmd == "failures":
        return failures(args.dir, args.job, as_json=args.as_json)
    if args.cmd == "why":
        return why(args.dir, args.name)
    if args.cmd == "reset":
        if not args.job and not args.all:
            parser.error("name a job, or pass --all")
        return _reset(args.dir, None if args.all else args.job)
    if args.cmd == "clear-cache":
        return _clear_cache(args.dir, args.name)
    if args.cmd == "prune":
        return _prune(args.dir, args.older_than, args.max_size, old_code=not args.keep_old_code)
    return status(args.dir, as_json=getattr(args, "as_json", False))


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        code = _run(parser, args)
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except (sqlite3.Error, OSError, _store.NewerState) as exc:
        _say(f"noredo: {_clean(exc)}", sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
