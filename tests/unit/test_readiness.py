from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.application.readiness import build_readiness_snapshot
from webarchiver.settings import Settings


def test_readiness_snapshot_reports_runtime_projection_without_durable_queue() -> None:
    db = _Db()
    settings = Settings(secret_key="x" * 40, local_readiness_mode=True, flaresolverr_endpoint="http://fs.local:8191")
    projected = [
        SimpleNamespace(status="queued", hints=SimpleNamespace(suppression_hint=None)),
        SimpleNamespace(status="suppressed", hints=SimpleNamespace(suppression_hint="search-results")),
    ]

    with patch("webarchiver.application.readiness.FrontierRunner") as runner_cls, patch(
        "webarchiver.application.readiness.build_ai_provider_status",
        return_value={"status": "not_configured", "api_key_configured": False},
    ), patch(
        "webarchiver.application.readiness.build_sandbox_provider_status",
        return_value={"status": "configured", "provider": "none"},
    ), patch(
        "webarchiver.application.readiness.build_artifact_storage_health",
        return_value={"profile": "webarchiver-artifact-storage-health-v1", "status": "healthy"},
    ), patch(
        "webarchiver.application.readiness.build_worker_preflight",
        return_value={"profile": "webarchiver-worker-preflight-v1", "status": "disabled"},
    ):
        runner_cls.return_value.project_frontier.return_value = projected
        result = build_readiness_snapshot(db, settings=settings)

    assert result["scheduler"]["frontier_item_count"] == 2
    assert result["scheduler"]["projection_available"] is True
    assert result["scheduler"]["durable_queue_enabled"] is False
    assert result["search"]["content_search_enabled"] is False
    assert "no_persisted_search_document_index" in result["search"]["limitations"]
    assert result["storage"]["status"] == "healthy"
    assert result["worker"]["profile"] == "webarchiver-worker-preflight-v1"
    assert result["proxy_pool"]["status"] == "disabled"
    assert result["credential_encryption"]["status"] == "unused"
    assert result["solver_adapters"]["selected"] == {"cloudflare": "flaresolverr", "captcha": None}
    assert result["solver_adapters"]["by_kind"]["cloudflare"][0]["status"] == "enabled"
    assert result["operator_surfaces"]["route_inventory"]["source"] == "app.routes"
    assert result["operator_surfaces"]["ai_provider_smoke"]["gate_mode"] == "version"


class _Query:
    def __init__(self, rows=None, count_value: int = 0) -> None:
        self.rows = rows or []
        self.count_value = count_value

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def limit(self, _limit):
        return self

    def group_by(self, *_args):
        return self

    def all(self):
        return self.rows

    def count(self):
        return self.count_value


class _Db:
    def query(self, *models):
        if len(models) > 1:
            return _Query(rows=[])
        model = models[0]
        name = getattr(model, "__name__", "")
        if name in {"GetCapture", "PostCapture"}:
            return _Query(count_value=0)
        return _Query(rows=[])
