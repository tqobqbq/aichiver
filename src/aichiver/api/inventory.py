from __future__ import annotations

from fastapi import FastAPI
from fastapi.routing import iter_route_contexts


def route_inventory(app: FastAPI) -> str:
    """Render every mounted ``METHOD path`` as ``docs/api-route-inventory.md``.

    Static mounts carry no methods and HEAD/OPTIONS are implied, so neither is listed.
    """
    routes = sorted(
        (route.path, method)
        for route in iter_route_contexts(app.routes)
        for method in route.methods or ()
        if method not in {"HEAD", "OPTIONS"}
    )
    rows = "\n".join(f"{method:<6} {path}" for path, method in routes)
    return (
        "# API 路由清单\n\n"
        "由 `aichiver route-inventory > docs/api-route-inventory.md` 从已挂载路由生成，不要手改。\n\n"
        f"```text\n{rows}\n```\n"
    )
