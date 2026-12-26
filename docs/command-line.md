# Command line

Installing noredo adds a `noredo` command. `python -m noredo` works too.

Every command looks for state the same way your scripts do: in `.noredo` at the root of the project you
run it from, or in `NOREDO_DIR` if it's set. `--dir PATH` points it somewhere else.

## `noredo status`

Shows every job, its failures, and what's in the cache.

```
$ noredo status
noredo 0.2.0, state in /home/me/project/.noredo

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

`failed x3` means the item has failed three times across runs. A job run with `.map()` also shows the size of its
saved results.

Running `noredo` with no command does the same.

Pass `--json` (`noredo status --json`) for machine-readable JSON output containing `version`, `state`, `jobs`, and `cache`.

## `noredo failures JOB`

Lists every failed item of a job with its full error, not only the first five. `--json` prints them as JSON.

## `noredo why [NAME]`

Shows which code changes made cached results be computed again, for one function or for all of them:

```
$ noredo why pipeline.embed
pipeline.embed
  computed again since 2026-12-27 10:12, because:
    helpers.clean changed
    openai went from 2.1.0 to 2.2.0
```

It compares the two newest versions of the code. Names and library versions are shown, never values.

## `noredo reset JOB`

Forgets a job's progress and the results saved by `.map()`, so the next run starts from the first item.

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
| `--max-size SIZE` | Also delete the oldest results until at most `SIZE` is left, such as `500MB` or `2GB`. |
| `--keep-old-code` | Keep results for older code versions. Use it with `--older-than` or `--max-size` to delete by age or size only. |

## `noredo clear-cache [NAME]`

Deletes cached results: all of them, or one function's by the name `noredo status` shows.

```
$ noredo clear-cache pipeline.embed
Deleted 12,408 results.
```

Job progress isn't touched, and neither are results saved by `.map()`.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | It worked, even if there was nothing to do. |
| 1 | The job or function doesn't exist, or the state couldn't be read. The reason is printed. |
| 2 | The command was written wrong. |

`noredo reset` with an unknown job says so and still exits with 0, because the job has no progress either way.

## `noredo --version`

Prints the installed version.
