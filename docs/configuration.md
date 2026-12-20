# Configuration

noredo works without any setup. This page covers where it keeps things and how to change that.

## Where state is kept

Job progress and cached results live in one SQLite file, `noredo.sqlite3`, inside a `.noredo` folder.
noredo picks the folder in this order:

1. `dir=` passed to `remaining()` or `@freshcache`
2. the `NOREDO_DIR` environment variable
3. `.noredo` at the root of your project: the nearest folder above the running script that contains
   `.git`, `.hg`, `pyproject.toml`, `setup.cfg` or `setup.py`
4. `.noredo` next to the running script, when there's no project root
5. `.noredo` in the current folder, in a REPL or notebook (also searched upwards for a project root)

So running `python scripts/job.py` from the project root and `python job.py` from inside `scripts/` use
the same state.

The folder gets its own `.gitignore`, so it never ends up in git.

Deleting the `.noredo` folder resets everything: every job and the whole cache.

## Environment variables

| Variable | What it does |
|---|---|
| `NOREDO_DIR` | Use this folder for state instead of `.noredo` at the project root. |
| `NOREDO_DISABLE` | `1` makes `@freshcache` run every function directly, without reading or writing the cache. |
| `NOREDO_QUIET` | `1` hides the `resuming ... skipped N finished items` line. |
| `NOREDO_KEY` | Sign cached results with this secret instead of your personal key. See below. |

## Signed results

Cached results are stored with pickle. Unpickling data from an untrusted source can run code, so noredo
signs every result it saves and only loads results with a valid signature.

The signing key is created the first time you use `@freshcache`, readable only by your user account:

| System | Key file |
|---|---|
| Windows | `%APPDATA%\noredo\key` |
| macOS | `~/Library/Application Support/noredo/key` |
| Linux | `$XDG_CONFIG_HOME/noredo/key`, usually `~/.config/noredo/key` |

What this means in practice:

- A `.noredo` folder you download, clone or copy from someone else is never loaded. Its results count as
  missing and are recomputed.
- Moving your project to another computer recomputes cached results, because the key is different. Job
  progress isn't signed and carries over.
- To share one cache on purpose (a team drive, CI runners, several machines), set `NOREDO_KEY` to the same
  secret everywhere. Treat it like a password: anyone who has it can make your program load their data.

If the key file can't be created, for example because the home folder is read-only, noredo warns and uses
a key that lasts for that run only. Set `NOREDO_KEY` to fix that.

## Durability

Progress and results are written with SQLite in write-ahead-log mode:

- If your program crashes or is killed, everything recorded before that point is kept.
- If the computer loses power, the last few items may be redone on the next run. They are never wrongly
  skipped.

## When things go wrong

noredo never lets its own storage break your program:

- If the state file is damaged, it's renamed to `noredo.sqlite3.corrupt-<time>`, a fresh one is started,
  and you get a warning.
- If the cache can't be read or written (disk full, read-only folder, a result too big to store), the
  function runs as if it weren't cached and you get one warning.
- If progress can't be saved, the loop keeps going with a warning. A rerun may then repeat items finished
  after that point.
- A state file written by a newer version of noredo is refused with a message asking you to upgrade, never
  misread.
