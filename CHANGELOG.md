# Changelog

## 0.2.0 (unreleased)

Results from a job can now be kept, change detection was rebuilt, and several ways to lose progress were closed.

**Upgrading:** cached results are recomputed once, job progress carries over, and older versions of noredo refuse a state
file that 0.2.0 has opened. [Details](https://github.com/Tejo0507/noredo/blob/main/docs/faq.md#from-01-to-02)

### New

- `remaining(...).map()` and `.amap()` keep what the function returns. A rerun loads finished results and computes only
  the rest.
- `processes=True` runs CPU-heavy functions on several cores, `rate="10/s"` limits how fast calls start, and
  `retry_on=TimeoutError` retries only what's worth retrying.
- `remaining(..., shard=(index, count))` splits a job over processes or machines (#14).
- `noredo why` shows which code change made results be recomputed.
- `noredo failures JOB` lists every failed item, and `noredo prune --max-size 500MB` limits the cache.
- `f.cache_info()` on cached functions. Type checkers see their real signature and extras.
- `noredo status --json` prints jobs, failures and cache entries as JSON, for scripts and dashboards.
  Thanks to @chenxiaokeng666-prog.
- `--dir` works after the command too, as in `noredo status --dir PATH`. Before, it had to come first.

### Fixed: change detection

Changes to these used to return old results and are now noticed:

- modules imported inside a function, and modules those import
- global dates, decimals, enums, compiled patterns, nested tuples and long lists
- functions kept in lists, dicts and class attributes, or used as a `sort` key
- methods wrapped by `lru_cache`, `cached_property`, a library's decorator or your own, nested classes, and metaclasses
- annotations of classes, which libraries such as Pydantic read
- `depends=` of a cached function that another cached function calls, and files inside a folder in `depends=`

Two things caused a recompute when nothing had changed: sets of text in a function's constants, and sets inside objects
passed as arguments. They no longer do.

### Fixed: loops

- An item that finishes while another is failing, or while Ctrl+C is handled, is always recorded. A second Ctrl+C stops
  at once.
- Items that appear twice run once with `.run()` too.
- Loops without a `key=` no longer swap or share progress when they run in a different order, when two scripts have the
  same file name, or when the list changes after `len()`.
- A function that uses `yield`, or returns a coroutine nobody awaits, raises an error. It used to count as finished.

### Fixed: storage

- Several processes can start at the same moment on a new, old or damaged state file.
- Progress that can still be read is recovered from a damaged file.
- An empty or damaged signing key is replaced. It used to be accepted.
- Connections of finished threads are closed.
- Commands that only look don't create a state folder, and `noredo status` works in terminals that can't show every
  character.
- Threads and tasks that ask for the same missing result compute it once.

### Faster

- On the machine it was measured on, recording an item is 6 to 10 times faster, reading a cached result more than 10
  times, and importing noredo takes about a third of the time. [Numbers](https://github.com/Tejo0507/noredo/pull/23)

## 0.1.1

- `noredo status`, `reset`, `prune` and `clear-cache` say "1 result" and "1 item" instead of "1 results".

## 0.1.0

First release.

- `remaining()`: loops that continue where a crash, a kill or Ctrl+C stopped them, with `async for`
  support.
- `remaining(...).run()` and `arun()`: retries, skipping failures until the next run, and parallel workers
  on threads or async tasks.
- `@freshcache`: a disk cache that forgets results when the function, anything of yours it uses, or a
  library it calls changes. Supports `ttl=`, `ignore=`, `depends=`, async functions and methods.
- Cached results are signed with a per-user key, so data noredo didn't write is never unpickled.
- State lives in `.noredo` at the project root, whatever folder a script is started from.
- `noredo` command: `status`, `reset`, `prune`, `clear-cache`.
