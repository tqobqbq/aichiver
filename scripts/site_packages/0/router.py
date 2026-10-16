"""Package 0's fixed resident Router entry."""

from __future__ import annotations

from site_package_sdk import url_blacklist

from .default_site import DEFAULT_SITE
from .no_fetch_site import NO_FETCH_SITE


def select(
    url: str,
    function_name: str,
    kwargs: dict[str, object],
) -> object:
    if type(kwargs) is not dict:
        raise TypeError("package kwargs must be a dict")
    site = NO_FETCH_SITE if url_blacklist.matches(url) else DEFAULT_SITE
    function = getattr(site, function_name)
    return function(**kwargs)


__all__ = ["select"]
