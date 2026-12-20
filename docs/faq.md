# Questions and answers

## How is this different from `functools.cache` or `lru_cache`?

Those keep results in memory, so they're gone when the program ends. `@freshcache` keeps them on disk
between runs, and knows when your code changed.

## How is this different from `joblib.Memory`?

`joblib.Memory` also caches to disk and notices when the decorated function's own code changes. It doesn't
notice changes to the functions and classes that function calls, or to the constants and settings it
reads. Most edits happen there, so with joblib you clear the cache by hand or get stale results.
`@freshcache` follows all of that.

## How is this different from checkpointing my loop by hand?

Hand-written checkpoints usually save progress every N items, so a crash loses up to N items of work.
They also need a separate file per job and break when the item order changes. `remaining()` records every
item as it finishes, identifies items by value so order doesn't matter, and needs no files of your own.

## Will a changed result ever come from the cache by mistake?

Only when the result depends on something that isn't code noredo can see: a file opened by name, an
environment variable, a database or a web page. [What noredo can't see](freshcache.md#what-noredo-cant-see)
lists these, with how to handle each one. Everything that is code is followed.

## Does it slow my program down?

`remaining()` adds one small database write per item, well under a millisecond. Reading a cached result
takes about the same. The first call to a cached function in each run also hashes its code, which takes a
few milliseconds.

## Is it safe to delete `.noredo`?

Yes. It resets every job and empties the cache, and nothing else depends on it.

## Should I commit `.noredo` to git?

No. It has its own `.gitignore` so it's left out automatically. Results in it are signed with your
personal key and wouldn't load for anyone else anyway.

## Can I use it with multiprocessing?

Yes. Each process opens its own connection, including processes started with `fork`. Several processes
can record progress in the same state folder safely. They don't split one job's items between them, so
give each process its own slice and key. See
[Several processes at once](remaining.md#several-processes-at-once).

## Does it work in Jupyter?

Yes. State goes into `.noredo` at your project root, or the notebook's folder if there's none.
`@freshcache` notices helpers you redefine in other cells.

## What happens when I upgrade noredo?

Your state file is upgraded in place when needed. Cached results stay valid unless the upgrade changes
how code is fingerprinted, in which case they're recomputed once.

## Which Python versions are supported?

Python 3.10 and newer on Windows, macOS and Linux. noredo has no dependencies.
