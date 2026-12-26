<div align="center">

# noredo

**Never redo work.** Python loops that pick up where they stopped after a crash, and a disk cache that
knows when your code changed.

[![PyPI](https://img.shields.io/pypi/v/noredo?style=flat-square&label=PyPI&color=3775A9)](https://pypi.org/project/noredo/)
[![CI](https://img.shields.io/github/actions/workflow/status/Tejo0507/noredo/ci.yml?branch=main&label=CI&style=flat-square)](https://github.com/Tejo0507/noredo/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%20to%203.14-3776AB?style=flat-square&logo=python&logoColor=white)](https://pypi.org/project/noredo/)
[![Dependencies](https://img.shields.io/badge/dependencies-none-2ea44f?style=flat-square)](https://github.com/Tejo0507/noredo/blob/main/pyproject.toml)
[![Downloads](https://img.shields.io/pepy/dt/noredo?style=flat-square&label=downloads)](https://pepy.tech/projects/noredo)
[![License](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](https://github.com/Tejo0507/noredo/blob/main/LICENSE)

[![A script crashes at item 4,000, reruns and continues from 4,000; a cached model call is recomputed only when its code changes](https://raw.githubusercontent.com/Tejo0507/noredo/main/docs/demo.gif)](https://github.com/Tejo0507/noredo/releases/download/v0.1.0/noredo-launch-film.mp4)

[Watch with sound](https://github.com/Tejo0507/noredo/releases/download/v0.1.0/noredo-launch-film.mp4) · [Docs](#documentation) · [Contributing](https://github.com/Tejo0507/noredo/blob/main/CONTRIBUTING.md) · [Discussions](https://github.com/Tejo0507/noredo/discussions)

</div>

Your script dies after 4,000 of 10,000 items. With noredo, you run it again and it only does the other 6,000:

```python
from noredo import remaining

for url, page in remaining(urls, key="pages").map(fetch, workers=8, retries=3):
    save(page)
```

You fix a helper function three files away. The next run recomputes the results that used it, and only those:

```python
from noredo import freshcache

@freshcache
def summarize(doc):
    return llm(PROMPT + clean(doc))
```

```
pip install noredo
```

No server, no setup and no dependencies: state is one SQLite file in your project. Python 3.10 or newer, on
Windows, macOS and Linux.

## Loops that survive crashes

Wrap what you loop over:

```python
for url in remaining(urls, key="scrape"):
    scrape(url)
```

```
$ python scrape.py
^C
$ python scrape.py
noredo: resuming 'scrape', skipped 4,000 finished items
```

An item is finished once the loop body has run for it. If the body raises, the process is killed or you press
Ctrl+C, that item is still unfinished and the next run starts with it.

Or hand over a function, and choose what to do with it:

| | |
|---|---|
| `.run(fn)` | Call `fn` for each item. Returns a report of what finished and what failed. |
| `.map(fn)` | Also keep what `fn` returned. Yields `(item, result)` in order, and loads finished results from disk. |
| `.arun(fn)`, `.amap(fn)` | The same for async code. |

All of them take the options a long job needs:

```python
report = remaining(urls, key="scrape").run(
    scrape,
    workers=8,
    rate="10/s",
    retries=3,
    retry_on=TimeoutError,
    errors="skip",
)
print(report)
```

```
scrape: 9,950 done, 0 skipped, 50 failed
```

The 50 failures are tried again on the next run. `processes=True` uses several CPU cores, and `shard=(0, 4)` splits a
job over four machines. [More about `remaining()`](https://github.com/Tejo0507/noredo/blob/main/docs/remaining.md)

## A cache that knows when your code changed

```python
@freshcache
def embed(text):
    return client.embeddings.create(input=clean(text), model=MODEL).data[0].embedding
```

Results are kept on disk between runs. noredo recomputes them when you change the function, any function or class of
yours it uses (however deep), a constant or setting it reads, or the version of a library it calls. Comments and
moving code around don't count.

When something is recomputed, you can ask for the reason:

```
$ noredo why
pipeline.embed
  computed again since 2026-12-27 10:12, because:
    helpers.clean changed
    openai went from 2.1.0 to 2.2.0
```

- `@freshcache(ttl="1d")` recomputes results older than a day.
- `@freshcache(ignore=["session"])` leaves out an argument that doesn't change the result.
- `@freshcache(depends=[Path("prompt.txt")])` adds a file the function reads.

[More about `@freshcache`](https://github.com/Tejo0507/noredo/blob/main/docs/freshcache.md), including
[what it can't see](https://github.com/Tejo0507/noredo/blob/main/docs/freshcache.md#what-noredo-cant-see)

## Is it the right tool?

noredo is for scripts, notebooks and batch jobs on one machine, or a few that each take a share: scraping, LLM and
embedding runs, data preparation, evaluations.

| If you need | Look at |
|---|---|
| Results in memory while the program runs | `functools.lru_cache` |
| A disk cache for NumPy arrays, where you clear it yourself after changing a helper | [joblib.Memory](https://joblib.readthedocs.io/en/stable/generated/joblib.Memory.html) |
| Only a cache that follows code changes, without loops | [checkpointer](https://pypi.org/project/checkpointer/) and [memodisk](https://pypi.org/project/memodisk/) do that too |
| A general key-value cache on disk | [diskcache](https://pypi.org/project/diskcache/) |
| Workflows with many steps, queues and schedules that outlive a machine | [DBOS](https://github.com/dbos-inc/dbos-transact-py), Temporal, Prefect or Airflow |

What it promises, and what it doesn't:

- **A finished item isn't run again.** A crash or kill of your program loses nothing that was recorded. After a power
  cut, the last few items may be redone, but none is wrongly skipped.
- **An item that was running when the program was killed runs again.** If that matters, for example for payments or
  emails, make the work safe to repeat.
- **Results are signed.** Only results saved with your key are loaded, so a `.noredo` folder from someone else can't
  run code.

## What it costs

Measured with [benchmarks/bench.py](https://github.com/Tejo0507/noredo/blob/main/benchmarks/bench.py) on a Windows 11 PC with Python 3.14:

| | |
|---|---|
| Record a finished item | 0.05 to 0.08 ms |
| Skip an item that's finished | 0.003 ms |
| Load a cached result | 0.03 to 0.05 ms |
| Compute and save a small result | 0.15 to 0.25 ms, more when the disk is busy |

That's nothing next to a web request, but it is slower than a function that takes microseconds.

## The command line

```
$ noredo status
Jobs
  scrape                                       9,950 done, 50 failed   (last 2026-12-20 12:09)
      failed x3: 'https://example.com/a'  ->  TimeoutError: timed out
Cache
  pipeline.embed                               12,408 results    96.0 MB  (3 code versions)
```

`noredo failures scrape` lists every failure, `noredo reset scrape` starts a job over, and `noredo prune` frees space
held by old code versions. [All commands](https://github.com/Tejo0507/noredo/blob/main/docs/command-line.md)

## Documentation

- [`remaining()`](https://github.com/Tejo0507/noredo/blob/main/docs/remaining.md): loops, saved results, retries, rates, processes, async and shards
- [`@freshcache`](https://github.com/Tejo0507/noredo/blob/main/docs/freshcache.md): what counts as a change, options, async functions, methods
- [Command line](https://github.com/Tejo0507/noredo/blob/main/docs/command-line.md)
- [Configuration](https://github.com/Tejo0507/noredo/blob/main/docs/configuration.md): where state lives, environment variables, signing key
- [Recipes](https://github.com/Tejo0507/noredo/blob/main/docs/recipes.md): scraping, LLM batches, embeddings, files, databases, and moving from joblib
- [Questions and answers](https://github.com/Tejo0507/noredo/blob/main/docs/faq.md), with fixes for common problems
- [Examples](https://github.com/Tejo0507/noredo/tree/main/examples) you can run
- [Roadmap](https://github.com/Tejo0507/noredo/blob/main/docs/roadmap.md) and [changelog](https://github.com/Tejo0507/noredo/blob/main/CHANGELOG.md)

## Contributing

Bug reports, ideas and pull requests are welcome. Start with [CONTRIBUTING.md](https://github.com/Tejo0507/noredo/blob/main/CONTRIBUTING.md),
or pick up a [good first issue](https://github.com/Tejo0507/noredo/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22good%20first%20issue%22).
If `@freshcache` missed a change it should have seen, or recomputed when it shouldn't have, please
[open an issue](https://github.com/Tejo0507/noredo/issues/new/choose) with a small example.

If noredo saved you a rerun, a star helps other people find it.

## License

MIT
