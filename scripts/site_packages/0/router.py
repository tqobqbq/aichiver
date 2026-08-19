"""Package 0 URL routing.

Package 0 is deployed with the application and provides the recursive default
crawler plus the persistent no-fetch policy.
"""

from __future__ import annotations

from .default_site import DEFAULT_SITE
from .no_fetch_site import NO_FETCH_SITE


def route(ctx, url: str):
    return NO_FETCH_SITE if ctx.url_blacklist.matches(url) else DEFAULT_SITE


__all__ = ["route"]
