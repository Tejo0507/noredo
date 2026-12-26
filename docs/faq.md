# Questions and answers

## How is this different from `functools.cache` or `lru_cache`?

Those keep results in memory, so they're gone when the program ends. `@freshcache` keeps them on disk
between runs, and knows when your code changed.

## How is this different from `joblib.Memory`?

`joblib.Memory` also caches to disk and notices when the decorated function's own code changes. It doesn't notice
changes to the functions and classes that function calls, or to the constants and settings it reads (checked with joblib
1.6.0). Most edits happen there, so with joblib you clear the cache by hand or get stale results. `@freshcache` follows
all of that.

joblib is better at large NumPy arrays: it can store them compressed and map them into memory. noredo pickles them.

## What about other caches that follow code changes?

noredo isn't the only one. [checkpointer](https://pypi.org/project/checkpointer/) and
[memodisk](https://pypi.org/project/memodisk/) also recompute when a function's helpers change, and
[charmonium.cache](https://pypi.org/project/charmonium.cache/) does in part. noredo adds loops that resume, results
signed against tampering, following of settings, library versions and names looked up at run time, and `noredo why`. If
you only need the cache, try them too.

## Is this a workflow engine?

No. Tools such as [DBOS](https://github.com/dbos-inc/dbos-transact-py), Temporal, Prefect and Airflow run workflows with
many steps, schedules and queues, usually with a database server or a service. noredo makes one loop or one function in a
script safe to rerun, with a file.

## How is this different from checkpointing my loop by hand?

Hand-written checkpoints usually save progress every N items, so a crash loses up to N items of work.
They also need a separate file per job and break when the item order changes. `remaining()` records every
item as it finishes, identifies items by value so order doesn't matter, and needs no files of your own.

## Will a changed result ever come from the cache by mistake?

Only when the result depends on something that isn't code noredo can see: a file opened by name, an
environment variable, a database or a web page. [What noredo can't see](freshcache.md#what-noredo-cant-see)
lists these, with how to handle each one. Everything that is code is followed.

## Does it slow my program down?

`remaining()` adds one small database write per item, usually under 0.1 ms. Reading a cached result takes about
0.04 ms, and saving one about 0.2 ms. Now and then a write waits several milliseconds for the disk. The first call to a
cached function in each run also hashes its code, which takes a few milliseconds. Run
[benchmarks/bench.py](../benchmarks/bench.py) to measure your own machine.

## Is it safe to delete `.noredo`?

Yes. It resets every job and empties the cache, and nothing else depends on it.

## Should I commit `.noredo` to git?

No. It has its own `.gitignore` so it's left out automatically. Results in it are signed with your
personal key and wouldn't load for anyone else anyway.

## Can I use it with multiprocessing?

Yes. Each process opens its own connection, including processes started with `fork`. Several processes
can record progress in the same state folder safely. To run one job on several cores, use
[`processes=True`](remaining.md#threads-or-processes). To split it over programs you start yourself, use
[`shard=`](remaining.md#splitting-a-job).

## Does it work in Jupyter?

Yes. State goes into `.noredo` at your project root, or the notebook's folder if there's none.
`@freshcache` notices helpers you redefine in other cells.

## What happens when I upgrade noredo?

Your state file is upgraded in place when needed. Cached results stay valid unless the upgrade changes
how code is fingerprinted, in which case they're recomputed once. An older version of noredo refuses a state file that a
newer one has upgraded, so upgrade everywhere at the same time.

### From 0.1 to 0.2

- Cached results are recomputed once, because 0.2 follows more of your code.
- Progress carries over. A loop without `key=` in a subfolder is now named after its path, such as `scripts/scrape:main`
  instead of `scrape:main`. Progress saved under the old name is found and continued.

## Which Python versions are supported?

Python 3.10 and newer on Windows, macOS and Linux. noredo has no dependencies.

# Fixing common problems

## My loop starts over every time

- The items change between runs. A timestamp or a random number inside an item makes it a new item. Pass `id=` with the
  part that stays the same.
- The items are `Path` objects of files your loop rewrites. Pass `id=str`.
- The key changes. In a notebook, give the loop a `key=`.
- The state folder changes. `noredo status` prints the folder it uses. Run it from the same place as your script.

## My loop finishes at once without doing anything

- An earlier run finished it. `noredo status` shows when, and `noredo reset JOB` starts it over.
- Something read the items ahead, such as `list(remaining(...))`. See
  [When an item counts as finished](remaining.md#when-an-item-counts-as-finished).

## `@freshcache` recomputes when I didn't change anything

Run `noredo why`. If it names something you didn't expect, that's what the function depends on. If a value that differs
in every run is an argument, leave it out with `ignore=`.

## `@freshcache` returned an old result

First check [what noredo can't see](freshcache.md#what-noredo-cant-see). If your case isn't there, it's a bug worth
[reporting](https://github.com/Tejo0507/noredo/issues/new/choose). `f.cache_clear()` or `noredo clear-cache` gets you
going again.

## "can't fingerprint a value of type ..."

An argument or item can't be turned into something noredo can compare, such as an open connection. Use `ignore=` for a
cached function, or `id=` for a loop.

## The state file keeps growing

Results for old versions of your code are kept so that undoing a change is instant. `noredo prune` deletes them, and
`noredo prune --max-size 1GB` limits the total.
