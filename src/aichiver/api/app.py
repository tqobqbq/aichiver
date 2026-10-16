from __future__ import annotations

from pathlib import Path
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from aichiver.api.origin import request_uses_origin
from aichiver.api.archive.routes import router as archive_router
from aichiver.api.captures import router as captures_router
from aichiver.api.crawl.plans import router as crawl_plans_router
from aichiver.api.domains import router as domains_router
from aichiver.api.frontend import router as package_frontend_router
from aichiver.api.crawl.frontier import router as frontier_router
from aichiver.api.overview import router as overview_router
from aichiver.api.package_render import router as package_render_router
from aichiver.api.replay import render_router, router as replay_router
from aichiver.api.readiness import router as readiness_router
from aichiver.api.packages import router as site_ai_router
from aichiver.api.learning.topic_review import router as topic_review_router
from aichiver.api.operator import router as operator_router
from aichiver.config import Settings, get_settings

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
DIST_DIR = WEB_DIR / "dist"
DIST_INDEX = DIST_DIR / "index.html"

_FRONTEND_NOT_BUILT_PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Aichiver Operations</title>
  </head>
  <body>
    <main style="max-width: 640px; margin: 15vh auto; font-family: system-ui, sans-serif; line-height: 1.5;">
      <h1>Aichiver Operations</h1>
      <p>The operator console frontend has not been built yet.</p>
      <p>Run <code>make frontend-install && make frontend-build</code> (requires Node.js), then restart the server.</p>
      <p>The JSON API remains fully available under <code>/api</code> and <code>/health</code>.</p>
    </main>
  </body>
</html>
"""


def create_app(
    *,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    if settings is None:
        settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        lifespan=lifespan,
    )
    app.state.resources = None

    @app.middleware("http")
    async def isolate_replay_origin(request, call_next):
        if request_uses_origin(request, settings.replay_origin) and not request.url.path.startswith("/render/"):
            return JSONResponse({"detail": "not found"}, status_code=404)
        if request_uses_origin(
            request,
            settings.package_render_origin,
        ) and not request.url.path.startswith("/package-render/"):
            return JSONResponse({"detail": "not found"}, status_code=404)
        return await call_next(request)

    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets"), check_dir=False), name="assets")

    @app.get("/health")
    async def health() -> dict[str, str]:
        # Liveness is deliberately database-free; component readiness belongs
        # to /api/readiness.
        return {"status": "ok", "app": settings.app_name}

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        if DIST_INDEX.is_file():
            return DIST_INDEX.read_text(encoding="utf-8")
        return _FRONTEND_NOT_BUILT_PAGE

    app.include_router(archive_router)
    app.include_router(domains_router)
    app.include_router(package_frontend_router)
    app.include_router(overview_router)
    app.include_router(package_render_router)
    app.include_router(captures_router)
    app.include_router(crawl_plans_router)
    app.include_router(frontier_router)
    app.include_router(site_ai_router)
    app.include_router(topic_review_router)
    app.include_router(replay_router)
    app.include_router(render_router)
    app.include_router(readiness_router)
    app.include_router(operator_router)

    @app.get("/{spa_path:path}", response_class=HTMLResponse, include_in_schema=False)
    def spa_fallback(spa_path: str) -> str:
        first = spa_path.split("/", 1)[0]
        if first in {"api", "assets", "render", "package-render", "health"}:
            raise HTTPException(status_code=404, detail="not found")
        return index()
    return app
