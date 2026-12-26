# Examples

Both run without any setup beyond `pip install noredo`.

## [resume.py](resume.py): carry on after a crash

```text
python resume.py --crash
python resume.py
```

The first run is killed at page 60. The second loads the 60 finished pages from disk, fetches the other 40
and prints the total for all 100. Run `noredo reset example-pages` to start again.

## [prompts.py](prompts.py): recompute only what a change affects

```text
python prompts.py
python prompts.py
```

The second run takes no time. Now change `PROMPT` or the body of `clean()` and run it again: the summaries are
recomputed, and `noredo why` says which change caused it. Editing `main()` or a comment recomputes nothing.
