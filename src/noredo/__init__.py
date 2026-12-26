from ._cache import CachedFunction, CacheInfo, freshcache
from ._loop import RunReport, remaining

__version__ = "0.2.0"

__all__ = ["CacheInfo", "CachedFunction", "RunReport", "__version__", "freshcache", "remaining", "reset"]


def reset(key: str | None = None, *, dir: str | None = None) -> int:
    from . import _store

    return _store.reset(_store.connect(dir), key)
