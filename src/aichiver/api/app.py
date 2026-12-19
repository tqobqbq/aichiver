from __future__ import annotations

from pathlib import Path
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from aichiver.api.failures import http_failure_detail
from aichiver.api.origin import same_origin
from aichiver.api.pagination import CursorError
from aichiver.api.archive.routes import router as archive_router
from aichiver.api.crawl.plans import router as crawl_plans_router
from aichiver.api.domains import router as domains_router
from aichiver.api.frontend import router as package_frontend_router
from aichiver.api.crawl.frontier import router as frontier_router
from aichiver.api.overview import router as overview_router
from aichiver.api.package_render import router as package_render_router
from aichiver.api.replay import render_router
from aichiver.api.readiness import router as readiness_router
from aichiver.api.packages import router as site_ai_router
from aichiver.api.learning.topic_review import router as topic_review_router
from aichiver.api.operator import router as operator_router
from aichiver.config import Settings, get_settings

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
DIST_DIR = WEB_DIR / "dist"
DIST_INDEX = DIST_DIR / "index.html"

# These operations only save settings, format a command or clear cooldown state; none starts work.
def _is_console_config_write(method: str, path: str) -> bool:
    base = "/api/site-ai/llm-config/api/"
    if not path.startswith(base):
        return False
    parts = path[len(base):].rstrip("/").split("/")
    match method, parts:
        case "PUT", ["config"] | ["calls", _]:
            return True
        case "PATCH", ["calls", _]:
            return True
        case "POST", ["preview"] | ["upstreams", "reset"] | ["calls", _, "preview"]:
            return True
        case "DELETE", ["calls", _, "override"]:
            return True
    return False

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

    @app.exception_handler(CursorError)
    async def invalid_cursor(_request, exc: CursorError):
        return JSONResponse(
            status_code=400,
            content={"detail": http_failure_detail(
                error_kind="validation_error",
                reason="invalid_cursor",
                next_action="fix_request",
                extras={"message": str(exc)},
            )},
        )

    @app.middleware("http")
    async def enforce_origin_boundaries(request, call_next):
        archive_payload = request.url.path.startswith(("/replay/render/", "/package-render/"))
        # A sandboxed document has Origin: null. It can read archive payloads,
        # but cannot issue credentialed console actions, even with Host checks off.
        if request.headers.get("origin") == "null" and not archive_payload:
            return JSONResponse({"detail": "archive sandbox cannot access console routes"}, status_code=403)
        if archive_payload and request.method == "OPTIONS":
            # Archived scripts send their own headers (X-Requested-With, ...); none of them select data.
            return JSONResponse({}, headers={
                "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": request.headers.get("access-control-request-headers", "content-type"),
                "Access-Control-Max-Age": "600",
            })
        if settings.console_only and (
            (
                request.method not in {"GET", "HEAD", "OPTIONS"}
                and not _is_console_config_write(request.method, request.url.path)
                and not request.url.path.startswith("/replay/render/")
            )
            or request.url.path.startswith("/frontend/")
        ):
            return JSONResponse(
                {"detail": "console_only: crawling and LLM execution are stopped"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        if (
            settings.enforce_write_origin
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and not request.url.path.startswith("/replay/render/")
            and not same_origin(request.headers.get("origin", ""), settings.app_origin)
        ):
            detail = (
                "frontend_action_origin_rejected"
                if request.url.path.startswith("/frontend/") and request.url.path.endswith("/_action")
                else "request origin rejected"
            )
            return JSONResponse(
                {"detail": detail}, status_code=403, headers={"Cache-Control": "no-store"},
            )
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
    app.include_router(crawl_plans_router)
    app.include_router(frontier_router)
    app.include_router(site_ai_router)
    app.include_router(topic_review_router)
    app.include_router(render_router)
    app.include_router(readiness_router)
    app.include_router(operator_router)

    @app.get("/{spa_path:path}", response_class=HTMLResponse, include_in_schema=False)
    def spa_fallback(spa_path: str) -> str:
        first = spa_path.split("/", 1)[0]
        if first in {"api", "assets", "render", "replay", "package-render", "health"}:
            raise HTTPException(status_code=404, detail="not found")
        return index()
    return app
