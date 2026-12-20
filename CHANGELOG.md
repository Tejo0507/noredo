# Changelog

## Unreleased

- `noredo status --json` prints jobs, failures and cache entries as JSON, for scripts and dashboards.
  Thanks to @chenxiaokeng666-prog.
- `--dir` works after the command too, as in `noredo status --dir PATH`. Before, it had to come first.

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
