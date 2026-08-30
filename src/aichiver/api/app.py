from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from aichiver.api.lifecycle import (
    ApiRuntimeBindings,
    RuntimeBindingFactory,
    api_lifespan,
)
from aichiver.api.origin import request_uses_origin
from aichiver.api.runtime import ApiRuntime
from aichiver.api.routes.archive.routes import (
    archive_commit_outcome_unknown_response,
    router as archive_router,
)
from aichiver.api.routes.captures import router as captures_router
from aichiver.api.routes.crawl_plans import router as crawl_plans_router
from aichiver.api.routes.domains import router as domains_router
from aichiver.api.routes.frontend import router as package_frontend_router
from aichiver.api.routes.frontier import router as frontier_router
from aichiver.api.routes.overview import router as overview_router
from aichiver.api.routes.package_render import router as package_render_router
from aichiver.api.routes.replay import render_router, router as replay_router
from aichiver.api.routes.readiness import router as readiness_router
from aichiver.api.routes.site_ai import router as site_ai_router
from aichiver.api.routes.learning.topic_review import router as topic_review_router
from aichiver.application.archive.service import ArchiveCommitOutcomeUnknown
from aichiver.settings import get_settings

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
    runtime_manager: ApiRuntime,
    runtime_binding_factory: RuntimeBindingFactory | None = None,
) -> FastAPI:
    settings = get_settings()
    binding_factory = runtime_binding_factory or (
        lambda _runtime: ApiRuntimeBindings()
    )
    app = FastAPI(
        title=settings.app_name,
        lifespan=api_lifespan(
            runtime=runtime_manager,
            binding_factory=binding_factory,
        ),
    )
    app.state.runtime_manager = runtime_manager
    app.state.site_ai_frontend = None
    app.state.site_ai_package_render = None
    app.add_exception_handler(
        ArchiveCommitOutcomeUnknown,
        archive_commit_outcome_unknown_response,
    )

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
    def health() -> JSONResponse:
        # Liveness is deliberately database-free. Detailed component readiness
        # belongs to /api/readiness and cannot turn this process probe into a
        # database or coordinator probe.
        return JSONResponse(
            {
                "status": "ok",
                "app": settings.app_name,
                "runtime_slots": runtime_manager.status_snapshot(),
            }
        )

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

    @app.get("/{spa_path:path}", response_class=HTMLResponse, include_in_schema=False)
    def spa_fallback(spa_path: str) -> str:
        first = spa_path.split("/", 1)[0]
        if first in {"api", "assets", "render", "package-render", "health"}:
            raise HTTPException(status_code=404, detail="not found")
        if DIST_INDEX.is_file():
            return DIST_INDEX.read_text(encoding="utf-8")
        return _FRONTEND_NOT_BUILT_PAGE
    return app
