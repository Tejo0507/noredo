import time

from noredo import freshcache

PROMPT = "Summarise in one line:"
REVIEWS = ["Great battery, poor screen.", "Arrived late but works.", "Would buy again."]


def model(prompt):
    time.sleep(0.5)
    return prompt.split(": ")[-1].upper()


def clean(text):
    return text.strip().rstrip(".")


@freshcache
def summarise(review):
    return model(f"{PROMPT} {clean(review)}")


def main():
    began = time.perf_counter()
    for review in REVIEWS:
        print(summarise(review))
    info = summarise.cache_info()
    print(f"{info.hits} from the cache, {info.misses} computed, {time.perf_counter() - began:.1f} s")


if __name__ == "__main__":
    main()
