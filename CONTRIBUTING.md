# Contributing to noredo

Thanks for helping. Bug reports, ideas, docs fixes and pull requests are all welcome.

Questions and early ideas go in [Discussions](https://github.com/Tejo0507/noredo/discussions). Issues are for
bugs and agreed pieces of work. To take an issue, comment on it and it will be assigned to you. Issues labelled
[`good first issue`](https://github.com/Tejo0507/noredo/labels/good%20first%20issue) are a good place to start.

Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).

## Set up

```text
git clone https://github.com/Tejo0507/noredo
cd noredo
python -m venv .venv
```

Then install it in editable mode with the development tools:

- Linux and macOS: `.venv/bin/pip install -e ".[dev]"`
- Windows: `.venv\Scripts\pip install -e ".[dev]"`

noredo has no runtime dependencies. The `dev` extra adds pytest, ruff and mypy.

## How the code is laid out

| File | What it does |
|---|---|
| `src/noredo/_loop.py` | `remaining()`, `.run()`, `.map()`, their async versions and `RunReport` |
| `src/noredo/_runner.py` | calling a function for each item: workers, processes, retries, rates, Ctrl+C and recording |
| `src/noredo/_keys.py` | the name a loop gets when it has no `key=` |
| `src/noredo/_cache.py` | the `@freshcache` decorator |
| `src/noredo/_code.py` | following a function's code and everything it uses (this is where change detection lives) |
| `src/noredo/_values.py` | hashing arguments and items by value |
| `src/noredo/_origin.py` | telling your files from libraries, and finding modules and versions |
| `src/noredo/_store.py` | the state folder, SQLite connections, schema and every query |
| `src/noredo/_why.py` | describing what changed between two versions of a function's code |
| `src/noredo/_signing.py` | the per-user signing key |
| `src/noredo/__main__.py` | the `noredo` command |
| `benchmarks/bench.py` | what noredo adds to each item and call |
| `examples/` | small programs that the tests also run |

## Branches and commits

Never commit straight to `main`. Make one branch per change, named after what it does:

| Prefix | Use for | Example |
|---|---|---|
| `feat/` | New behavior | `feat/status-json` |
| `fix/` | Bug fixes | `fix/windows-path-key` |
| `docs/` | Documentation only | `docs/faq-multiprocessing` |
| `chore/` | Tooling, CI, dependencies | `chore/ci-python-3.15` |

Split the work into small commits that each make sense on their own, and write subjects in the imperative mood,
such as "Add a JSON mode to noredo status". Push the branch and open a pull request. It's merged once CI passes
and it has been reviewed.

## Before you open a pull request

```text
pytest -q
ruff check .
ruff format --check .
mypy
```

If you touched anything on the path of an item or a cached call, run `python benchmarks/bench.py` before and after, with
nothing else running, and put both in the pull request.

CI runs the same checks on Linux, Windows and macOS with Python 3.10 to 3.14, and installs the built package
into an empty environment. Coverage has to stay above 85%.

## Code style

- Plain, readable names. A good name beats a comment, so there are no comments or docstrings in the code.
- No runtime dependencies. Everything uses the standard library.
- Never let noredo's own storage break the user's program. A storage problem becomes a warning and the program
  keeps running.
- Anything that changes what counts as "the same item" or "the same code" needs a test that runs a real script in
  a fresh process, because that's how users meet it.
- Add a test when it protects real behavior, not one that just repeats the code.

## Reporting change-detection misses

The most useful bug report is a case where `@freshcache` returned an old result after you changed code. Please
include the smallest pair of files that shows it: the code before, the code after, and the call.

## Security

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md), not as public issues.

## License

By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE).
