"""Package 0 lifecycle hooks."""


def prepare(ctx) -> None:
    del ctx


def trial(ctx) -> None:
    del ctx


__all__ = ["prepare", "trial"]
