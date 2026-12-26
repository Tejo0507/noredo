# Roadmap

What might come next, in rough order. Nothing here is promised, and none of it exists yet. To influence the order, say
what you need in [Discussions](https://github.com/Tejo0507/noredo/discussions).

## Likely

- **Relative times in `noredo status`** ([#13](https://github.com/Tejo0507/noredo/issues/13), a good first issue).
- **Grouped writes** for loops with very short items. Today each item is one database write, so items that take
  microseconds are dominated by it. Grouping means losing up to a group on a kill, so it would be opt-in.
- **Follow a function's code in `.map()`**, so a job can be told to recompute results when `fn` changes. Until then, put
  `@freshcache` on the function.

## Being considered

- **Other ways to store results** than pickle, for example Parquet for data frames, without adding dependencies to
  noredo itself.
- **Moving state between machines**: exporting one job or one function's results and importing them with a shared key.
- **A pytest plugin** that keeps caches out of tests.

## Not planned

- **A server, a scheduler or a web page.** noredo is a library with a file. For workflows across machines, use a tool
  made for that.
- **Exactly-once execution.** No library can promise that for work with outside effects. An item that was running when
  the program was killed runs again.
- **Runtime dependencies.**
