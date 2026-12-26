# `@freshcache`

`@freshcache` keeps a function's results on disk between runs, and forgets them when the code behind them
changes.

```python
from noredo import freshcache

@freshcache
def summarize(text):
    return llm(PROMPT + text)
```

A call reuses a saved result when the arguments are equal and nothing the result depends on has changed.

## What counts as a change

noredo looks at the function and follows everything of yours it reaches, however deep. Any of these
changes means the result is recomputed:

- the function's own code
- any function of yours it calls, and anything those call
- methods of your classes that it uses, including methods of objects passed in as arguments
- module-level constants and settings it reads, such as `MODEL = "large"` or `CONFIG = {...}`
- the simple settings of objects it uses, such as `client.model`, `client.base_url` or a timeout
- functions and classes it looks up by name with `getattr(module, "name")` or `globals()["name"]`
- modules it imports by name with `importlib.import_module("plugins.fast")`
- default argument values
- the version of any library it calls
- modules it imports inside its body: any change of code in them counts, not only the parts it uses
- docstrings, and the annotations of classes, because programs can read both
- the Python version (3.12 to 3.13, for example)

These don't count:

- comments, blank lines and formatting
- moving code up or down in the file
- editing functions it never uses
- API keys, tokens and passwords stored on objects, so rotating a key keeps the cache

### What noredo can't see

Some inputs aren't code, so noredo can't know about them. Pass them as arguments, or list them with
`depends=`:

- files the function opens by name, such as `open("data.csv")`. Passing a `Path` as an argument covers
  the file's contents automatically.
- environment variables read inside the function, such as `os.environ["MODEL"]`
- data fetched from a database or the web: use `ttl=` if it goes stale
- global values changed while the program runs
- what's inside an object that belongs to a library, such as the loaded weights of a model kept in a global. Its type,
  its library's version and its simple settings count.
- functions written in C or another compiled language, beyond their library's version

## Arguments

Arguments are compared by value. `f(3)`, `f(x=3)` and `f(3, power=2)` (when 2 is the default) are the
same call. Lists, dicts (in any key order), sets, tuples, dataclasses, NumPy arrays, pandas data and most
picklable objects work.

- **Paths to files:** a `pathlib.Path` argument covers the file's size and modification time, so editing
  an input file recomputes. A folder is compared by name only; put it in `depends=` to cover the files inside.
- **Your own objects:** an instance of your own class carries that class's code, so editing one of its
  methods recomputes.
- **Objects that can't be pickled** (an object holding a lock or a network session) are compared by their
  attributes. Keys, tokens and passwords on them count, so two users' clients don't share results. Only a keyed hash
  is stored, never the value.
- **Functions and lambdas** passed as arguments are compared by their code.

An argument noredo can't compare at all, such as a generator, raises an error that names it. Leave it out
with `ignore=` if it doesn't change the result.

## Options

```python
@freshcache(ignore=(), depends=(), ttl=None, dir=None, name=None)
```

| Option | What it does |
|---|---|
| `ignore` | Names of arguments that don't change the result, such as a session, a logger or a progress callback. |
| `depends` | Anything else the result relies on: modules (every function in them counts), files or folders as `Path` objects (compared by content), functions or values. |
| `ttl` | Recompute results older than this. Seconds, a `timedelta`, or text such as `"30m"`, `"12h"`, `"7d"`, `"2w"`. |
| `dir` | Where to keep results for this function. See [Configuration](configuration.md). |
| `name` | The name results are stored under. Defaults to `module.function`. Set it to keep results when you rename or move a function. |

```python
from pathlib import Path

import prompts

@freshcache(ignore=["session"], depends=[prompts, Path("system_prompt.txt")], ttl="7d")
def answer(question, session):
    ...
```

## Async functions

`@freshcache` works on `async def` functions the same way:

```python
@freshcache
async def fetch(url):
    async with httpx.AsyncClient() as client:
        return (await client.get(url)).text
```

## Methods

Decorating a method works. `self` counts like any other argument, so instances with different settings
get separate results, and editing the class's code recomputes:

```python
class Translator:
    def __init__(self, language):
        self.language = language

    @freshcache
    def translate(self, text):
        ...
```

## Calls at the same time

When several threads or async tasks ask for the same missing result, one computes it and the others wait for it. If it
fails, the others try for themselves. Different processes don't wait for each other.

## What's returned

Exceptions are never cached: a call that raises runs again next time.

Results come back as fresh copies, so changing a returned list or dict doesn't change what's stored.

A result that can't be pickled, such as a generator or an open file, is returned with a warning and not
saved.

## Managing the cache

Each decorated function has a few extras:

| | |
|---|---|
| `f.cache_clear()` | Delete every saved result of `f`. Returns how many were deleted. |
| `f.cache_clear(stale_only=True)` | Delete results saved for older versions of `f`'s code and keep the current ones. |
| `f.cache_info()` | Hits and misses in this process, and the number and size in bytes of the results saved for the current code. |
| `f.uncached(...)` | Call the original function, skipping the cache. |
| `f.cache_name` | The name results are stored under. |

From a terminal, `noredo status` shows each function's results and size, and `noredo prune` frees the
space held by old code versions. See [Command line](command-line.md).

## Why was it recomputed?

`noredo why` names what changed between the two newest versions of a function's code:

```
$ noredo why pipeline.embed
pipeline.embed
  computed again since 2026-12-27 10:12, because:
    helpers.clean changed
    openai went from 2.1.0 to 2.2.0
```

Programs that use Python's `logging` get the same message from the `noredo` logger, at level `INFO`, as it happens.

It explains code changes only. A call with new arguments, or a result older than `ttl=`, is computed without a message.

## Switching it off

`NOREDO_DISABLE=1` makes every `@freshcache` function run as if it weren't decorated, without reading or
writing the cache. Use it when you want to be sure you're running fresh.

## Notebooks

`@freshcache` works in Jupyter and IPython. When you redefine a helper in another cell, the next call
notices. Code is checked once per executed cell, so loops inside a cell stay fast.

## When it isn't worth it

Reading a saved result takes a fraction of a millisecond. That's a big saving for work that takes
seconds or costs money, such as LLM calls, web requests and heavy computation. For a function that already
runs in microseconds, the cache makes it slower.
