def prepare(ctx) -> None:
    ctx.periodic.register("refresh", 3600)
    ctx.frontend.register(name="example", static_root="frontend")


def trial(ctx) -> None:
    del ctx


__all__ = ["prepare", "trial"]
