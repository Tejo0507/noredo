# Command line

Installing noredo adds a `noredo` command. `python -m noredo` works too.

Every command looks for state the same way your scripts do: in `.noredo` at the root of the project you
run it from, or in `NOREDO_DIR` if it's set. `--dir PATH` points it somewhere else.

## `noredo status`

Shows every job, its failures, and what's in the cache.

```
$ noredo status
noredo 0.1.0, state in /home/me/project/.noredo

Jobs
  scrape                                       9,950 done, 50 failed   (last 2026-12-20 12:09)
      failed x3: 'https://example.com/a'  ->  TimeoutError: timed out
      failed x1: 'https://example.com/b'  ->  HTTPError: 503
      ... and 48 more
  summaries                                    1,200 done   (last 2026-12-19 18:40)

Cache
  pipeline.embed                               12,408 results    96.0 MB  (3 code versions)
  pipeline.summarize                              812 results     1.2 MB  (1 code version)
```

`failed x3` means the item has failed three times across runs.

Running `noredo` with no command does the same.

Pass `--json` (`noredo status --json`) for machine-readable JSON output containing `version`, `state`, `jobs`, and `cache`.

## `noredo reset JOB`

Forgets a job's progress, so the next run starts from the first item.

```
$ noredo reset scrape
Forgot 10,000 items.
```

`noredo reset --all` forgets every job.

## `noredo prune`

Frees space held by results for old versions of your code. For each cached function it keeps the results
for the newest code version and deletes the rest.

```
$ noredo prune
Deleted 9,310 results.
```

| Option | What it does |
|---|---|
| `--older-than AGE` | Also delete results older than `AGE`, such as `30d`, `12h` or `2w`. |
| `--keep-old-code` | Keep results for older code versions. Use it with `--older-than` to delete by age only. |

## `noredo clear-cache [NAME]`

Deletes cached results: all of them, or one function's by the name `noredo status` shows.

```
$ noredo clear-cache pipeline.embed
Deleted 12,408 results.
```

Job progress isn't touched.

## `noredo --version`

Prints the installed version.
