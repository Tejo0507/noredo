from __future__ import annotations

import argparse
import datetime as dt
import json
import sys

from . import __version__, _duration, _store


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _plural(n: int, word: str) -> str:
    return word if n == 1 else word + "s"


def status(directory: str | None, *, as_json: bool = False) -> int:
    root = _store.home(directory)
    conn = _store.connect(directory)
    rows = _store.jobs(conn)
    entries = _store.cache_summary(conn)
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
                    "failures": [
                        {"label": label, "attempts": attempts, "error": error}
                        for label, attempts, error in _store.failures(conn, job)
                    ],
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
    print(f"noredo {__version__}, state in {root}\n")
    if rows:
        print("Jobs")
        for job, done, failed, updated in rows:
            when = dt.datetime.fromtimestamp(updated).strftime("%Y-%m-%d %H:%M")
            extra = f", {failed:,} failed" if failed else ""
            print(f"  {job:<40} {done:>8,} done{extra}   (last {when})")
            for label, attempts, error in _store.failures(conn, job)[:5]:
                print(f"      failed x{attempts}: {label}  ->  {error}")
            if failed > 5:
                print(f"      ... and {failed - 5:,} more")
    else:
        print("Jobs: none yet")
    print("\nCache" if entries else "\nCache: empty")
    for name, count, size, versions in entries:
        label = _plural(count, "result")
        code = f"{versions} {_plural(versions, 'code version')}"
        print(f"  {name:<40} {count:>8,} {label:<8}{_human(size or 0):>9}  ({code})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="noredo", description="Never redo work: inspect and reset noredo state.")
    dir_help = "state folder (default: $NOREDO_DIR, else .noredo at the project root)"
    parser.add_argument("--dir", help=dir_help)
    parser.add_argument("--version", action="version", version=f"noredo {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", default=argparse.SUPPRESS, help=dir_help)
    sub = parser.add_subparsers(dest="cmd")
    p_status = sub.add_parser("status", parents=[common], help="show jobs, failures and cache size")
    p_status.add_argument("--json", action="store_true", dest="as_json", help="output status as JSON")
    p_reset = sub.add_parser("reset", parents=[common], help="forget a job's progress so it starts over")
    p_reset.add_argument("job", nargs="?", help="job key; omit with --all to reset every job")
    p_reset.add_argument("--all", action="store_true")
    p_clear = sub.add_parser("clear-cache", parents=[common], help="delete cached results")
    p_clear.add_argument("name", nargs="?", help="cache name as shown by status; omit to clear everything")
    p_prune = sub.add_parser(
        "prune", parents=[common], help="delete results for old versions of your code, or older than a cutoff"
    )
    p_prune.add_argument("--older-than", metavar="AGE", help="also delete results older than AGE, e.g. 30d, 12h")
    p_prune.add_argument("--keep-old-code", action="store_true", help="keep results for earlier code versions")
    args = parser.parse_args(argv)

    if args.cmd in (None, "status"):
        return status(args.dir, as_json=getattr(args, "as_json", False))
    if args.cmd == "reset":
        if not args.job and not args.all:
            parser.error("name a job, or pass --all")
        n = _store.reset(_store.connect(args.dir), None if args.all else args.job)
        print(f"Forgot {n:,} {_plural(n, 'item')}.")
        return 0
    if args.cmd == "clear-cache":
        conn = _store.connect(args.dir)
        n = _store.cache_clear(conn, args.name)
        if args.name and not n:
            print(f"No cache named {args.name!r}. Run `python -m noredo status` to list them.", file=sys.stderr)
            return 1
        _store.vacuum(conn)
        print(f"Deleted {n:,} {_plural(n, 'result')}.")
        return 0
    if args.cmd == "prune":
        try:
            age = _duration.seconds(args.older_than)
        except ValueError as exc:
            parser.error(str(exc))
        conn = _store.connect(args.dir)
        n = _store.cache_prune(conn, older_than=age, old_code=not args.keep_old_code)
        _store.vacuum(conn)
        print(f"Deleted {n:,} {_plural(n, 'result')}.")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
