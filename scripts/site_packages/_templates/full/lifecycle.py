def prepare(ctx) -> None:
    ctx.periodic.register("refresh", 3600)


def trial(ctx) -> None:
    del ctx


__all__ = ["prepare", "trial"]
