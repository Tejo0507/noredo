import os
import sys
import time

from noredo import remaining


def fetch(page):
    time.sleep(0.02)
    if "--crash" in sys.argv and page == 60:
        print("the power goes out at page 60")
        os._exit(1)
    return f"contents of page {page}"


def main():
    pages = remaining(range(100), key="example-pages")
    total = 0
    for _page, text in pages.map(fetch):
        total += len(text)
    print(pages.report)
    print(f"{total:,} characters in all 100 pages")


if __name__ == "__main__":
    main()
