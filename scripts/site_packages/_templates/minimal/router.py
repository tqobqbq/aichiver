from .site import SITE


def route(ctx, url: str):
    del ctx, url
    return SITE


__all__ = ["route"]
