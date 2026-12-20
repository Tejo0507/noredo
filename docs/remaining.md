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

## Arguments

```python
remaining(items, key=None, *, id=None, dir=None, quiet=False)
```

| Argument | What it does |
|---|---|
| `items` | Anything you can loop over: a list, a generator, a file, a database cursor, an async iterable. |
| `key` | The job's name. Runs with the same key share progress. Defaults to the file and function that call `remaining()`, so naming it is optional but recommended. |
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

New items are picked up on the next run. Add URLs to the list and only the new ones run. Removing items
doesn't matter either.

## The job key

Runs with the same key share progress. Without `key=`, the key is `<file>:<function>`, for example
`scrape:main`. When one function contains several `remaining()` calls, the second gets `#2`, the third
`#3`, in the order they first run, so they never share progress by accident. Editing code above a loop
doesn't change its key.

Naming the key yourself is clearer and lets two scripts share one job.

## Progress bars

`len()` of a `remaining()` gives the number of items left, so tqdm and similar tools show the right total:

```python
from tqdm import tqdm

for url in tqdm(remaining(urls, key="scrape")):
    scrape(url)
```

`len()` needs items that have a length, such as a list.

## `.run()`: retries, skipping failures and parallel work

Hand over a function instead of writing the loop:

```python
report = remaining(urls, key="scrape").run(scrape, workers=8, retries=2, errors="skip")
print(report)
```

```
scrape: 9,950 done, 0 skipped, 50 failed
```

```python
remaining(items, key=...).run(fn, *, workers=1, retries=0, delay=1.0, errors="raise")
```

| Argument | What it does |
|---|---|
| `fn` | Called once per remaining item. A plain function or an `async def` function. |
| `workers` | How many items run at the same time. Plain functions run on threads, async functions as tasks. |
| `retries` | Extra attempts for an item that raises. |
| `delay` | Seconds to wait before the first retry. The wait doubles after each attempt. |
| `errors` | `"raise"` stops at the first item that still fails after its retries. `"skip"` records the failure and carries on. |

Failed items are never marked finished, so the next run tries them again. `noredo status` lists them with
their error messages.

With `errors="raise"` and several workers, no new items start after the first failure. Items already
running finish and are recorded, then the error is raised.

Items are read lazily: at most twice the number of workers are taken from `items` at a time, so a huge
generator or a database cursor isn't read ahead.

`.run()` returns a `RunReport`:

| Field | Meaning |
|---|---|
| `done` | Items finished in this run. |
| `skipped` | Items an earlier run had finished. |
| `failed` | A list of `(item, exception)` for items that failed in this run. |
| `ok` | `True` when nothing failed. |

### Threads or processes

Threads suit work that waits on the network or disk, such as HTTP requests, API calls and database
queries. For heavy pure-Python computation, split items across processes yourself, each with its own
key, or use a process pool inside `fn`.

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

`arun()` takes the same arguments as `.run()`. A plain function passed to `arun()` runs in a thread so it
doesn't block the event loop.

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

## Several processes at once

Several processes can use the same state folder at the same time. Each one records its own progress
safely. They don't divide the work between them, though: two processes running the same job from the
start will both work on the first unfinished items. To split a job, give each process its own slice of
the items and its own key.
