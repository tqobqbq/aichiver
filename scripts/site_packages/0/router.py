"""Package 0's fixed resident Router entry.

The host never routes a blacklisted apex to a package, so every call uses the
shared default site.
"""

from __future__ import annotations

from .default_site import DEFAULT_SITE


def select(url: str, function_name: str, kwargs: dict[str, object]) -> object:
    del url
    return getattr(DEFAULT_SITE, function_name)(**kwargs)


__all__ = ["select"]


PROCESS_URL_CONCURRENCY = 8
