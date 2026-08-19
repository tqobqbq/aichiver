from .handlers.default_site import DEFAULT_SITE
from .handlers.no_fetch_site import NO_FETCH_SITE


def route(ctx, url: str):
    return NO_FETCH_SITE if ctx.url_blacklist.matches(url) else DEFAULT_SITE


__all__ = ["route"]
