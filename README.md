# noredo

**Never redo work.** Two small tools for anyone who runs long Python jobs: scrapers, LLM batch runs,
data pipelines, experiments.

```python
from noredo import freshcache, remaining

@freshcache
def summarize(doc):
    return llm(PROMPT + doc)

for doc in remaining(docs, key="summaries"):
    save(summarize(doc))
```

`@freshcache` saves results on disk and drops them when your code changes. `remaining()` makes the
loop continue where it stopped after a crash. Kill the script on item 4,000 of 10,000, run it again, and it starts at 4,001. Change the prompt
or a helper function and only the affected results are recomputed. Nothing else changes in your code.

```
pip install noredo
```

No dependencies. Python 3.10+.

## `remaining()`: loops that survive crashes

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

An item counts as finished once the loop body has run for it and the loop moves on. If the body
raises, the process is killed, the laptop sleeps or you press Ctrl+C, that item is still unfinished
and the next run starts with it. Progress is written to disk after every item, so even `kill -9`
loses nothing.

- **New items are picked up.** Add URLs to the list and rerun: only the new ones run.
- **Works with tqdm.** `tqdm(remaining(items, key=...))` shows the work that's left.
- **Big or unpicklable items?** Say what identifies them: `remaining(rows, key="x", id=lambda r: r["url"])`.
- **`key`** names the job. Leave it out and it defaults to the file and function name.

### `.run()`: skip failures now, retry them next time

When you'd rather not write the loop yourself, hand over the function:

```python
report = remaining(urls, key="scrape").run(scrape, retries=2, errors="skip")
print(report)
```

```
scrape: 9,950 done, 0 skipped, 50 failed
```

`retries` tries a failing item again with a growing delay. With `errors="skip"` an item that still
fails is recorded and the loop carries on. The next run retries only the failures.

## `@freshcache`: a disk cache that knows when your code changed

```python
@freshcache
def embed(text: str) -> list[float]:
    return client.embeddings.create(input=clean(text), model=MODEL).data[0].embedding
```

Results are kept between runs. They're thrown away when you change:

- the function itself,
- **any function of yours it calls, however deep** (`clean`, whatever `clean` calls, methods of your classes),
- module-level constants it uses (`MODEL = "..."`),
- the version of a library it calls.

Comments, blank lines and moving code around don't count. `functools.cache` forgets everything when
the process ends. `joblib.Memory` notices when the decorated function changes, but not when a
helper it calls changes, which is where most edits happen.

Other details:

- Equal calls share a result however they're written: `f(3)`, `f(x=3)`, `f(3, power=2)`.
- An argument that is a `pathlib.Path` to a file also covers the file's size and modification time,
  so editing an input file recomputes.
- Exceptions are never cached.
- `async def` functions work.
- `@freshcache(ignore=["session"])` leaves arguments that don't affect the result out of the key.
- `NOREDO_DISABLE=1` switches caching off. `summarize.cache_clear()` empties one function's cache, and
  `summarize.cache_clear(stale_only=True)` keeps only the results for the current code.

## The command line

```
$ python -m noredo status
Jobs
  scrape                                       9,950 done, 50 failed   (last 2026-12-20 12:09)
      failed x3: 'https://example.com/a'  ->  TimeoutError: timed out
      ...
Cache
  pipeline.embed                               12,408 results    96.0 MB  (3 code versions)
```

`python -m noredo reset scrape` starts a job from the top. `python -m noredo clear-cache` deletes
every cached result, and `python -m noredo clear-cache pipeline.embed` deletes one function's.

State lives in `.noredo/` in the current folder: one SQLite file, with a `.gitignore` inside so it
stays out of git. Set `NOREDO_DIR` to keep it elsewhere.

## Limits

- Run scripts from the same folder each time, or set `NOREDO_DIR`, so they find their state.
- Code-change detection follows what a function references by name: globals, closures, module
  attributes, classes. It doesn't see methods called on an object it was passed (`obj.method()` where
  `obj` is an argument), or code loaded dynamically with `getattr` or `importlib`. Use `cache_clear()`
  when you change code like that.
- Objects such as an API client are counted by type, not state. A cached function gives the same
  result for the same arguments, whatever the client is configured with. Make that setting an argument
  if it changes the result.
- Results are stored with pickle. Only open a `.noredo` folder you or your own code created.

## License

MIT
