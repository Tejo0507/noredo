# Recipes

Complete answers to common jobs. Each one can be stopped at any point and run again.

- [Resume a web scraper after a crash](#resume-a-web-scraper-after-a-crash)
- [Run a large LLM batch without paying twice](#run-a-large-llm-batch-without-paying-twice)
- [Recompute embeddings only when something changed](#recompute-embeddings-only-when-something-changed)
- [Convert a folder of files on all cores](#convert-a-folder-of-files-on-all-cores)
- [Import rows into a database](#import-rows-into-a-database)
- [Replace a hand-written list of finished items](#replace-a-hand-written-list-of-finished-items)
- [Move from joblib.Memory](#move-from-joblibmemory)

## Resume a web scraper after a crash

```python
import requests
from noredo import remaining

def fetch(url):
    reply = requests.get(url, timeout=20)
    reply.raise_for_status()
    return reply.text

urls = open("urls.txt").read().split()
pages = remaining(urls, key="pages").map(
    fetch,
    workers=8,
    rate="5/s",
    retries=3,
    retry_on=(requests.ConnectionError, requests.Timeout),
    errors="skip",
)
for url, page in pages:
    print(url, len(page))
```

Downloaded pages are kept, so the loop sees all of them on every run and only fetches what's missing. A page that fails
is left out and tried again next time. `noredo failures pages` lists those with their errors.

## Run a large LLM batch without paying twice

```python
import openai
from noredo import remaining

client = openai.OpenAI()

def classify(review):
    reply = client.chat.completions.create(
        model="gpt-5-mini",
        messages=[{"role": "user", "content": f"Is this review positive or negative? {review}"}],
    )
    return reply.choices[0].message.content

reviews = open("reviews.txt", encoding="utf-8").read().splitlines()
for review, answer in remaining(reviews, key="reviews-v1").map(
    classify, workers=8, rate="500/m", retries=5, retry_on=openai.RateLimitError
):
    print(answer, review)
```

Every answer is saved as soon as it arrives. If the program dies, the only calls made again are the few that were
running at that moment, at most one per worker.

`.map()` doesn't look at your code, so after changing the prompt, change the key too, for example to `reviews-v2`. To
have that noticed for you, use `@freshcache` as in the next recipe.

## Recompute embeddings only when something changed

```python
import openai
from noredo import freshcache

client = openai.OpenAI()
MODEL = "text-embedding-3-small"

def clean(text):
    return " ".join(text.split())

@freshcache
def embed(text):
    return client.embeddings.create(input=clean(text), model=MODEL).data[0].embedding

vectors = [embed(line) for line in open("documents.txt", encoding="utf-8")]
```

Change `MODEL` or `clean()` and the vectors are computed again. Change anything `embed()` doesn't use and they come from
disk. `noredo why embed` names the change that caused a recompute.

## Convert a folder of files on all cores

```python
import gzip
import os
from pathlib import Path
from noredo import remaining

def compress(path):
    path.with_suffix(".gz").write_bytes(gzip.compress(path.read_bytes()))

if __name__ == "__main__":
    files = sorted(Path("logs").glob("*.log"))
    print(remaining(files, key="compress").run(compress, workers=os.cpu_count(), processes=True))
```

New and edited files are picked up on the next run, because a `Path` counts as the file's current size and modification
time. The `if __name__ == "__main__":` line is needed whenever you use `processes=True`.

## Import rows into a database

```python
import csv
import sqlite3
from noredo import remaining

db = sqlite3.connect("shop.db")
db.execute("CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, total REAL)")

with open("orders.csv", newline="") as source:
    for row in remaining(csv.DictReader(source), key="orders", id=lambda row: row["id"]):
        with db:
            db.execute("INSERT OR REPLACE INTO orders VALUES (?, ?)", (row["id"], row["total"]))
```

If the program is killed between the insert and noredo's own record of it, that row is imported again. `INSERT OR
REPLACE` makes this harmless. Do the same with anything that must not happen twice: give it an ID the other side can
recognise.

## Replace a hand-written list of finished items

If you have something like this:

```python
done = set(open("done.txt").read().split())
for url in urls:
    if url in done:
        continue
    work(url)
    with open("done.txt", "a") as log:
        log.write(url + "\n")
```

it becomes:

```python
for url in remaining(urls, key="work"):
    work(url)
```

To keep the progress you already have, run this once first. It records the old items without doing their work:

```python
remaining(open("done.txt").read().split(), key="work").run(lambda url: None)
```

## Move from joblib.Memory

```python
from joblib import Memory

memory = Memory("cache")

@memory.cache(ignore=["session"])
def load(url, session):
    return parse(session.get(url).text)
```

becomes:

```python
from noredo import freshcache

@freshcache(ignore=["session"])
def load(url, session):
    return parse(session.get(url).text)
```

joblib recomputes when `load()` itself changes. noredo also does when `parse()`, or a constant or class either of them
uses, changes. Results are computed once more after the switch, since the two store them differently. Stay with joblib if
you cache large NumPy arrays: it can memory-map them, and noredo can't.
