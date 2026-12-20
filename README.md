# noredo

**Never redo work.** Python loops that pick up where they stopped after a crash, and a disk cache that
knows when your code changed.

```python
from noredo import freshcache, remaining

@freshcache
def summarize(doc):
    return llm(PROMPT + doc)

for doc in remaining(docs, key="summaries"):
    save(summarize(doc))
```

Kill the script on item 4,000 of 10,000 and run it again: it starts at 4,001. Change the prompt or a
helper function and only the results that depend on it are recomputed.

```
pip install noredo
```

No dependencies. Python 3.10 or newer, on Windows, macOS and Linux.

## Loops that survive crashes

```python
from noredo import remaining

for url in remaining(urls, key="scrape"):
    scrape(url)
```

```
$ python scrape.py
^C
$ python scrape.py
noredo: resuming 'scrape', skipped 4,000 finished items
```

An item counts as finished once the loop body has run for it. If the body raises, the process is killed,
the laptop sleeps or you press Ctrl+C, that item is still unfinished and the next run starts with it.

Hand over a function instead, and noredo can retry it, skip failures and run items in parallel:

```python
report = remaining(urls, key="scrape").run(scrape, workers=8, retries=2, errors="skip")
print(report)
```

```
scrape: 9,950 done, 0 skipped, 50 failed
```

The 50 failures are tried again on the next run. [More about `remaining()`](https://github.com/Tejo0507/noredo/blob/main/docs/remaining.md)

## A cache that knows when your code changed

```python
from noredo import freshcache

@freshcache
def embed(text):
    return client.embeddings.create(input=clean(text), model=MODEL).data[0].embedding
```

Results are kept on disk between runs. noredo forgets them when you change the function, any function
or class of yours it uses (however deep), a constant or setting it reads, or the version of a library it
calls. Comments and moving code around don't count.

`functools.cache` forgets everything when the process ends. `joblib.Memory` notices when the decorated
function changes, but not when a helper it calls changes, which is where most edits happen.

A few options cover the rest:

- `@freshcache(ttl="1d")` recomputes results older than a day.
- `@freshcache(ignore=["session"])` leaves out an argument that doesn't change the result.
- `@freshcache(depends=[Path("prompt.txt")])` adds a file the function reads.

[More about `@freshcache`](https://github.com/Tejo0507/noredo/blob/main/docs/freshcache.md)

## The command line

```
$ noredo status
Jobs
  scrape                                       9,950 done, 50 failed   (last 2026-12-20 12:09)
      failed x3: 'https://example.com/a'  ->  TimeoutError: timed out
Cache
  pipeline.embed                               12,408 results    96.0 MB  (3 code versions)
```

`noredo reset scrape` starts a job over, `noredo prune` frees space held by old code versions, and
`noredo clear-cache` empties the cache. [All commands](https://github.com/Tejo0507/noredo/blob/main/docs/command-line.md)

## Where things are kept

Everything lives in one SQLite file in `.noredo/` at the root of your project, the nearest folder above
your script with a `.git`, `pyproject.toml` or similar. It has its own `.gitignore`, so it stays out of
git. Cached values are signed with a key kept in your user folder, so a `.noredo` folder copied from
someone else is never loaded. [Configuration and security](https://github.com/Tejo0507/noredo/blob/main/docs/configuration.md)

## Documentation

- [`remaining()`](https://github.com/Tejo0507/noredo/blob/main/docs/remaining.md): loops, retries, parallel and async work
- [`@freshcache`](https://github.com/Tejo0507/noredo/blob/main/docs/freshcache.md): what counts as a change, options, async functions, methods
- [Command line](https://github.com/Tejo0507/noredo/blob/main/docs/command-line.md)
- [Configuration](https://github.com/Tejo0507/noredo/blob/main/docs/configuration.md): where state lives, environment variables, signing key
- [Questions and answers](https://github.com/Tejo0507/noredo/blob/main/docs/faq.md)

## License

MIT
