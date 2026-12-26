# `remaining()`

`remaining()` wraps anything you loop over and skips the items an earlier run already finished.

```python
from noredo import remaining

for url in remaining(urls, key="scrape"):
    scrape(url)
```

## When an item counts as finished

An item is recorded as finished when the loop body has run for it and the loop asks for the next item.
These leave the current item unfinished, so the next run starts with it:

- the loop body raises an exception
- the process is killed, including `kill -9` and closing the terminal
- you press Ctrl+C
- the machine sleeps, loses power after the item started, or crashes
- the loop ends early with `break`

Progress is written to disk after every item. Nothing is kept in memory until the end.

A finished item isn't run again. An item that was in progress when the program was killed is, even if its work was
nearly done, because noredo can't know how far it got. If repeating an item does harm, such as charging a card twice,
make the work itself safe to repeat, for example with an idempotency key.

Looping is what marks items finished, so anything that reads ahead marks items before you've used them:
`list(remaining(urls))` marks all of them, and so does a library that prefetches. Use [`.run()`](#run-call-a-function-for-each-item)
or [`.map()`](#map-keep-the-results) when several items are handled at once.

If the saved progress can't be read at all, for example because the disk is gone, `remaining()` raises an error. Starting
from the first item without telling you would be worse.

## Arguments

```python
remaining(items, key=None, *, id=None, shard=None, dir=None, quiet=False)
```

| Argument | What it does |
|---|---|
| `items` | Anything you can loop over: a list, a generator, a file, a database cursor, an async iterable. |
| `key` | The job's name. Runs with the same key share progress. Defaults to the file and function that call `remaining()`, so naming it is optional but recommended. |
| `shard` | `(index, count)`: work on only this share of the items. See [Splitting a job](#splitting-a-job). |
| `id` | A function that returns what identifies an item. See [Identifying items](#identifying-items). |
| `dir` | Where to keep state for this job. See [Configuration](configuration.md). |
| `quiet` | Don't print the `resuming ... skipped N finished items` line. `NOREDO_QUIET=1` does the same everywhere. |

## Identifying items

By default an item is identified by its value: two items are the same if they are equal. Strings,
numbers, tuples, lists, dicts, dataclasses, paths and most objects that can be pickled all work. A dict is
the same item whatever order its keys are in. `1`, `1.0`, `True` and `"1"` are four different items.

Pass `id=` when items are large, contain things that can't be compared (open connections, locks), or
change in ways that shouldn't matter:

```python
for row in remaining(rows, key="import", id=lambda row: row["id"]):
    insert(row)
```

A `Path` stands for the file as it is now: its size and modification time are part of the item, so an edited file is
worked on again. That also means a loop that rewrites its files in place would see them as new next time. Use `id=str`
to go by the path alone:

```python
for path in remaining(folder.glob("*.json"), key="reformat", id=str):
    reformat(path)
```

An item that appears twice in one job is worked on once.

New items are picked up on the next run. Add URLs to the list and only the new ones run. Removing items
doesn't matter either.

## The job key

Runs with the same key share progress. Without `key=`, the key is the script's path in your project
and the function, for example `scripts/scrape:main`. When one function contains several `remaining()` calls, the second
gets `#2`, the third `#3`, in the order they're written, so they never share progress by accident. Editing other code in
the file doesn't change a loop's key. Adding another loop above it in the same function does.

In a notebook or a REPL there's no file to go by, so an unnamed loop starts over when you edit its cell. noredo warns
about that once. Pass `key=` there.

Naming the key yourself is clearer and lets two scripts share one job.

## Progress bars

`len()` of a `remaining()` gives the number of items left, so tqdm and similar tools show the right total:

```python
from tqdm import tqdm

for url in tqdm(remaining(urls, key="scrape")):
    scrape(url)
```

`len()` needs items that have a length, such as a list.

## `.run()`: call a function for each item

Hand over a function instead of writing the loop:

```python
report = remaining(urls, key="scrape").run(scrape, workers=8, retries=2, errors="skip")
print(report)
```

```
scrape: 9,950 done, 0 skipped, 50 failed
```

```python
remaining(items, key=...).run(
    fn, *, workers=1, retries=0, delay=1.0, errors="raise", retry_on=Exception, rate=None, processes=False
)
```

| Argument | What it does |
|---|---|
| `fn` | Called once per remaining item. A plain function or an `async def` function. |
| `workers` | How many items run at the same time. Plain functions run on threads, async functions as tasks. |
| `retries` | Extra attempts for an item that raises. |
| `delay` | Seconds to wait before the first retry. The wait doubles after each attempt. |
| `errors` | `"raise"` stops at the first item that still fails after its retries. `"skip"` records the failure and carries on. |
| `retry_on` | The exception class, or a tuple of them, worth retrying. Other errors fail at once. |
| `rate` | The most calls to start per second: a number, or text such as `"10/s"`, `"500/m"` or `"3000/h"`. Calls are spaced evenly across all workers, and retries count. |
| `processes` | `True` runs `fn` in other processes. See [Threads or processes](#threads-or-processes). |

Failed items are never marked finished, so the next run tries them again. `noredo status` lists them with
their error messages, and `noredo failures JOB` shows them all.

With `errors="raise"` and several workers, no new items start after the first failure. Items already
running finish and are recorded, then the error is raised.

Ctrl+C works the same way: running items finish and are recorded. Press it again to stop at once, and those items run
again next time.

`fn` has to do its work before it returns. A function that uses `yield`, or that returns a coroutine nobody awaits,
raises an error instead of being recorded as finished.

Items are read lazily: at most twice the number of workers are taken from `items` at a time, so a huge
generator or a database cursor isn't read ahead.

`.run()` returns a `RunReport`:

| Field | Meaning |
|---|---|
| `done` | Items finished in this run. |
| `skipped` | Items an earlier run had finished. |
| `failed` | A list of `(item, exception)` for items that failed in this run. |
| `ok` | `True` when nothing failed. |

## `.map()`: keep the results

`.map()` takes the same arguments as `.run()`, saves what the function returns, and gives you each item with its result:

```python
for url, page in remaining(urls, key="pages").map(fetch, workers=8):
    index(page)
```

Pairs come in the order of the items, whatever order they finish in. On a rerun, finished results are read from disk and
only the rest are computed, so the loop always sees every item. That's the difference from `for url in remaining(urls)`,
which only sees the unfinished ones.

- Results are handed over as they're ready, never collected in memory. The function runs a little ahead of your loop: at
  most twice the number of workers.
- With `errors="skip"`, failed items are left out. The report is in `.report` when the loop ends:

  ```python
  pages = remaining(urls, key="pages")
  for url, page in pages.map(fetch, errors="skip"):
      ...
  print(pages.report.failed)
  ```

- A result has to be picklable. One that isn't fails its item with an error that says so.
- Results are signed with your key, like the cache. If the key changes, they're computed again.
- `.map()` doesn't watch the function's code. If you change `fn`, finished results stay as they are until you run
  `noredo reset JOB`. To recompute after code changes, put `@freshcache` on the function.
- An item finished by a plain loop or `.run()` has no saved result, so `.map()` computes it.

### Threads or processes

Threads suit work that waits on the network or disk, such as HTTP requests, API calls and database
queries. For heavy pure-Python computation, use processes:

```python
if __name__ == "__main__":
    remaining(images, key="resize").run(resize, workers=8, processes=True)
```

- `fn` has to be defined at the top level of a module, and items and results have to be picklable.
- The script needs the `if __name__ == "__main__":` line, as with any use of processes in Python.
- Processes are started fresh and never forked, on every system, unless your program chose a method with
  `multiprocessing.set_start_method()`.
- If a worker process dies, for example because memory ran out, the job stops with an error that says so. What was
  recorded stays recorded, and the items that were running run again next time.

## Async code

Loop with `async for`:

```python
async for url in remaining(url_stream, key="scrape"):
    await scrape(url)
```

It works over async iterables and plain ones.

`.run()` with an `async def` function starts its own event loop. Inside code that's already async, use
`arun()`:

```python
report = await remaining(urls, key="scrape").arun(fetch, workers=20, retries=3)
```

`arun()` takes the same arguments as `.run()`, apart from `processes`. A plain function passed to `arun()` runs in a
thread so it doesn't block the event loop.

`amap()` is `.map()` for async code:

```python
async for url, page in remaining(urls, key="pages").amap(fetch, workers=20):
    ...
```

## Starting over

```python
import noredo

noredo.reset("scrape")
```

or from a terminal:

```
noredo reset scrape
```

`noredo.reset()` with no key forgets every job.

This also deletes results saved by `.map()`.

## Splitting a job

`shard=(index, count)` gives a loop one share of the items, for several processes, machines or CI jobs:

```python
index = int(sys.argv[1])
for url in remaining(urls, key="scrape", shard=(index, 4)):
    scrape(url)
```

Start it with 0, 1, 2 and 3. Every item belongs to exactly one shard, chosen from its value, so all of them need the same
list and the same `count`, but the order doesn't matter. Shares are about equal, not exactly. `len()` counts only the
shard's own items.

Processes on one machine can use the same key and the same state folder, and `noredo status` then shows the whole job.
Separate machines each need their own state folder: SQLite can't safely share this file over a network drive.

Without `shard=`, several processes running the same job record progress safely but don't divide the work. Each one
starts with the first unfinished item it knows of.
