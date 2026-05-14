from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from webarchiver.api.routes_auth import router as auth_router
from webarchiver.api.routes_captures import router as captures_router
from webarchiver.api.routes_domains import router as domains_router
from webarchiver.api.routes_executions import router as executions_router
from webarchiver.api.routes_frontier import router as frontier_router
from webarchiver.api.routes_generated_scripts import router as generated_scripts_router
from webarchiver.api.routes_overview import router as overview_router
from webarchiver.api.routes_plugin import router as plugin_router
from webarchiver.api.routes_proxies import router as proxies_router
from webarchiver.api.routes_replay import router as replay_router
from webarchiver.api.routes_route_packages import router as route_packages_router
from webarchiver.api.routes_readiness import router as readiness_router
from webarchiver.api.routes_router import router as router_router
from webarchiver.api.routes_review_dashboard import router as review_dashboard_router
from webarchiver.api.routes_scripts import router as scripts_router
from webarchiver.api.routes_script_templates import router as script_templates_router
from webarchiver.api.routes_search import router as search_router
from webarchiver.api.routes_topic_review import router as topic_review_router
from webarchiver.api.routes_tables import router as tables_router
from webarchiver.settings import get_settings

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
STATIC_DIR = WEB_DIR / "static"
INDEX_TEMPLATE = WEB_DIR / "templates" / "index.html"


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/health")
    def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "app": settings.app_name})

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return INDEX_TEMPLATE.read_text(encoding="utf-8")

    app.include_router(auth_router)
    app.include_router(domains_router)
    app.include_router(executions_router)
    app.include_router(overview_router)
    app.include_router(captures_router)
    app.include_router(frontier_router)
    app.include_router(review_dashboard_router)
    app.include_router(scripts_router)
    app.include_router(script_templates_router)
    app.include_router(generated_scripts_router)
    app.include_router(router_router)
    app.include_router(search_router)
    app.include_router(topic_review_router)
    app.include_router(proxies_router)
    app.include_router(tables_router)
    app.include_router(replay_router)
    app.include_router(plugin_router)
    app.include_router(readiness_router)
    app.include_router(route_packages_router)
    return app


app = create_app()
