from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from webarchiver.application.readiness import build_readiness_snapshot
from webarchiver.settings import Settings


class _Query:
    def __init__(self, *, rows: list[object] | None = None, count_value: int = 0) -> None:
        self.rows = rows or []
        self.count_value = count_value

    def filter(self, *_args: object) -> "_Query":
        return self

    def all(self) -> list[object]:
        return self.rows

    def count(self) -> int:
        return self.count_value


class _Db:
    def __init__(self, *, invalid_package_status_count: int = 0) -> None:
        self.package_query_count = 0
        self.invalid_package_status_count = invalid_package_status_count

    def query(self, model: object) -> _Query:
        name = getattr(model, "__name__", "")
        if name == "GetUrl":
            return _Query(count_value=5)
        if "suppression_reason" in str(model):
            return _Query(rows=[("search-results",)])
        if name == "GetCapture":
            return _Query(count_value=2)
        if name == "PostCapture":
            return _Query(count_value=1)
        if name == "SiteAiPackage":
            self.package_query_count += 1
            return _Query(
                count_value={
                    1: 2,
                    2: 1,
                    3: self.invalid_package_status_count,
                }[self.package_query_count]
            )
        if name == "ApexDomain":
            return _Query(count_value=1)
        if name == "LlmJob":
            return _Query(count_value=3)
        return _Query()

    def get(self, model: object, identifier: int) -> object | None:
        assert getattr(model, "__name__", "") == "SiteAiPackage"
        assert identifier == 0
        return SimpleNamespace(id=0, status="active")


def test_readiness_snapshot_reports_fresh_routing_and_frontier_state() -> None:
    db = _Db()
    settings = Settings(
        secret_key="x" * 40,
        local_readiness_mode=True,
        flaresolverr_endpoint="http://fs.local:8191",
    )

    with (
        patch(
            "webarchiver.application.readiness.build_ai_provider_status",
            return_value={"status": "not_configured", "api_key_configured": False},
        ),
        patch(
            "webarchiver.application.readiness.build_sandbox_provider_status",
            return_value={"status": "configured", "provider": "none"},
        ),
        patch(
            "webarchiver.application.readiness.build_artifact_storage_health",
            return_value={
                "profile": "webarchiver-artifact-storage-health-v1",
                "status": "healthy",
            },
        ),
        patch(
            "webarchiver.application.readiness.solver_statuses",
            return_value={
                "selected": {"cloudflare": "flaresolverr", "captcha": None},
                "by_kind": {"cloudflare": [{"status": "enabled"}]},
            },
        ),
        patch(
            "webarchiver.application.readiness.build_proxy_pool_status",
            return_value={"status": "disabled"},
        ),
        patch(
            "webarchiver.application.readiness.build_credential_encryption_status",
            return_value={"status": "unused"},
        ),
    ):
        result = build_readiness_snapshot(db, settings=settings)

    assert result["scheduler"] == {
        "frontier_item_count": 5,
        "eligible_count": 4,
        "suppression_counts": {"search-results": 1},
        "available": True,
    }
    assert result["governance"] == {
        "active_package_count": 2,
        "updating_package_count": 1,
        "invalid_package_status_count": 0,
        "waiting_apex_count": 1,
        "unfinished_job_count": 3,
        "default_package_active": True,
    }
    assert result["search"]["capture_count"] == 3
    assert result["search"]["content_search_enabled"] is False
    assert "no_persisted_search_document_index" in result["search"]["limitations"]
    assert result["storage"]["status"] == "healthy"
    assert result["proxy_pool"]["status"] == "disabled"
    assert result["credential_encryption"]["status"] == "unused"
    assert result["solver_adapters"]["selected"] == {
        "cloudflare": "flaresolverr",
        "captcha": None,
    }
    assert result["readiness_summary"]["status"] == "ready"
    assert result["operator_surfaces"]["route_inventory"]["source"] == "app.routes"
