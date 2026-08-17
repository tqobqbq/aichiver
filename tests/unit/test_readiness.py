from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from webarchiver.application.readiness import (
    _safe_artifact_bootstrap,
    build_readiness_snapshot,
)
from webarchiver.artifact_locator import pack_artifact_id
from webarchiver.db.bootstrap import ensure_default_site_ai_package
from webarchiver.db.models import SiteAiPackage
from webarchiver.settings import Settings


class _Query:
    def __init__(
        self, *, rows: list[object] | None = None, count_value: int = 0
    ) -> None:
        self.rows = rows or []
        self.count_value = count_value

    def filter(self, *_args: object) -> "_Query":
        return self

    def all(self) -> list[object]:
        return self.rows

    def count(self) -> int:
        return self.count_value


class _Db:
    def __init__(self, *, frontier_state_count: int = 5) -> None:
        self.package_query_count = 0
        self.frontier_state_count = frontier_state_count

    def query(self, model: object) -> _Query:
        name = getattr(model, "__name__", "")
        if name == "GetUrl":
            return _Query(count_value=5)
        if name == "GetUrlState":
            return _Query(count_value=self.frontier_state_count)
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
                }[self.package_query_count]
            )
        if name == "ApexDomain":
            return _Query(count_value=1)
        if name == "LlmJob":
            return _Query(count_value=3)
        return _Query()

    def get(
        self,
        model: object,
        identifier: int,
        *,
        populate_existing: bool = False,
    ) -> object | None:
        assert getattr(model, "__name__", "") == "SiteAiPackage"
        assert identifier == 0
        assert populate_existing is True
        return SimpleNamespace(id=0, is_active=True)


def _snapshot(
    db: _Db | Session,
    *,
    artifact_bootstrap_status: str = "ready",
) -> dict[str, object]:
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
            "webarchiver.application.readiness._build_db_schema_status",
            return_value=None,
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
            "webarchiver.application.readiness._safe_artifact_bootstrap",
            return_value={
                "profile": "webarchiver-empty-artifact-bootstrap-v1",
                "status": artifact_bootstrap_status,
                "artifact_file_id": 0,
                "artifact_id": "0",
                "written_bytes": 1,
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
        return build_readiness_snapshot(db, settings=settings)


def test_empty_artifact_readiness_uses_lossless_artifact_wire_id() -> None:
    artifact_id = pack_artifact_id(8_192, 1)
    settings = SimpleNamespace(
        local_artifact_root="/unused",
        local_artifact_packfile_max_bytes=1,
    )
    with (
        patch(
            "webarchiver.application.readiness.LocalArtifactStorage",
            return_value=object(),
        ),
        patch(
            "webarchiver.application.readiness.require_empty_artifact",
            return_value=(
                SimpleNamespace(id=0, written_bytes=1),
                SimpleNamespace(id=artifact_id),
            ),
        ),
    ):
        payload = _safe_artifact_bootstrap(object(), settings)  # type: ignore[arg-type]

    assert payload["artifact_id"] == str(artifact_id)


def test_readiness_snapshot_reports_fresh_routing_and_frontier_state() -> None:
    result = _snapshot(_Db())

    assert result["scheduler"] == {
        "frontier_item_count": 5,
        "frontier_state_count": 5,
        "missing_state_count": 0,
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
    assert result["artifact_bootstrap"]["status"] == "ready"
    assert result["proxy_pool"]["status"] == "disabled"
    assert result["credential_encryption"]["status"] == "unused"
    assert result["solver_adapters"]["selected"] == {
        "cloudflare": "flaresolverr",
        "captcha": None,
    }
    assert result["readiness_summary"]["status"] == "ready"
    assert result["operator_surfaces"]["route_inventory"]["source"] == "app.routes"


def test_readiness_fails_closed_when_a_get_url_state_is_missing() -> None:
    result = _snapshot(_Db(frontier_state_count=4))

    assert result["scheduler"]["available"] is False
    assert result["scheduler"]["missing_state_count"] == 1
    assert result["readiness_summary"]["status"] == "not_ready"
    assert (
        result["readiness_summary"]["checks"]["scheduler_frontier_available"] is False
    )


def test_readiness_fails_closed_when_empty_artifact_bootstrap_is_missing() -> None:
    result = _snapshot(_Db(), artifact_bootstrap_status="error")

    assert result["readiness_summary"]["status"] == "not_ready"
    assert result["readiness_summary"]["checks"]["artifact_bootstrap_ready"] is False
    assert "empty Artifact bootstrap is incomplete" in result["readiness_summary"]["reasons"]


def test_readiness_bypasses_cached_default_package_deleted_externally(
    postgres_database_engine: Engine,
) -> None:
    with Session(
        postgres_database_engine,
        expire_on_commit=False,
    ) as stale_session:
        ensure_default_site_ai_package(stale_session)
        stale_session.commit()
        cached = stale_session.get(SiteAiPackage, 0)
        assert cached is not None and cached.is_active is True

        with Session(postgres_database_engine) as external_session:
            current = external_session.get(SiteAiPackage, 0)
            assert current is not None
            external_session.delete(current)
            external_session.commit()

        result = _snapshot(stale_session)

    assert result["governance"]["default_package_active"] is False
    assert (
        result["readiness_summary"]["checks"][
            "site_ai_package_registry_available"
        ]
        is False
    )
    assert result["readiness_summary"]["status"] == "not_ready"


def test_readiness_bypasses_cached_default_package_inactivated_externally(
    postgres_database_engine: Engine,
) -> None:
    with Session(
        postgres_database_engine,
        expire_on_commit=False,
    ) as stale_session:
        ensure_default_site_ai_package(stale_session)
        stale_session.commit()
        cached = stale_session.get(SiteAiPackage, 0)
        assert cached is not None and cached.is_active is True

        with Session(postgres_database_engine) as external_session:
            current = external_session.get(SiteAiPackage, 0)
            assert current is not None
            current.is_active = False
            external_session.commit()

        result = _snapshot(stale_session)

    assert result["governance"]["default_package_active"] is False
    assert (
        result["readiness_summary"]["checks"][
            "site_ai_package_registry_available"
        ]
        is False
    )
    assert result["readiness_summary"]["status"] == "not_ready"
