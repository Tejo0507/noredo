from __future__ import annotations

from collections.abc import Awaitable, Callable

from noredo import CacheInfo, RunReport, freshcache, remaining


@freshcache
def plain(text: str, times: int = 1) -> list[str]:
    return [text] * times


@freshcache(ttl="1h", ignore=["times"])
def with_options(text: str, times: int = 1) -> str:
    return text * times


@freshcache
async def coroutine(text: str) -> bytes:
    return text.encode()


class Client:
    @freshcache
    def fetch(self, url: str) -> int:
        return len(url)


def check() -> None:
    lines: list[str] = plain("a", times=2)
    text: str = with_options("a")
    size: int = Client().fetch("url")
    info: CacheInfo = plain.cache_info()
    removed: int = with_options.cache_clear(stale_only=True)
    version: str = plain.code_version()
    direct: list[str] = plain.uncached("a")
    function: Callable[[str], Awaitable[bytes]] = coroutine
    report: RunReport = remaining(["a"], key="job").run(plain, workers=2, retry_on=OSError, rate="5/s")
    for item, result in remaining(["a"], key="job").map(with_options):
        joined: str = item + result
        print(joined)
    print(lines, text, size, info, removed, version, direct, function, report)


async def check_async() -> None:
    data: bytes = await coroutine("a")
    async for item, result in remaining([1, 2], key="job").amap(double):
        total: int = item + result
        print(total, data)


async def double(n: int) -> int:
    return n * 2
