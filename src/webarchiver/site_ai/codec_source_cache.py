from __future__ import annotations

import os
import threading
from collections import OrderedDict
from pathlib import Path

_DEFAULT_CAPACITY = 512
_LOCK = threading.RLock()
_CACHE: OrderedDict[tuple[str, int, int], str] = OrderedDict()


def read_text_cached(path: Path) -> str:
    resolved = path.expanduser().resolve(strict=False)
    stat = resolved.stat()
    key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    capacity = cache_capacity()
    if capacity <= 0:
        return resolved.read_text(encoding="utf-8")
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached
    source = resolved.read_text(encoding="utf-8")
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None:
            _CACHE.move_to_end(key)
            return cached
        for old_key in list(_CACHE):
            if old_key[0] == key[0]:
                del _CACHE[old_key]
        _CACHE[key] = source
        _CACHE.move_to_end(key)
        while len(_CACHE) > capacity:
            _CACHE.popitem(last=False)
    return source


def clear() -> None:
    with _LOCK:
        _CACHE.clear()


def info() -> dict[str, object]:
    with _LOCK:
        return {
            "capacity": cache_capacity(),
            "size": len(_CACHE),
            "paths": [key[0] for key in _CACHE],
        }


def cache_capacity() -> int:
    try:
        value = int(os.environ.get("WEBARCHIVER_CODEC_SOURCE_CACHE_SIZE", "") or _DEFAULT_CAPACITY)
    except ValueError:
        return _DEFAULT_CAPACITY
    return max(0, value)


__all__ = ["cache_capacity", "clear", "info", "read_text_cached"]
