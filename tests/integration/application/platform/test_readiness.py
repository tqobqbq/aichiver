from __future__ import annotations

from types import SimpleNamespace

from unittest.mock import patch

from sqlalchemy import Engine

from sqlalchemy.orm import Session

from aichiver.application.platform.readiness import build_readiness_snapshot

from aichiver.db.bootstrap import ensure_default_site_ai_package

from aichiver.db.models import SiteAiPackage

from aichiver.settings import Settings


class _Query:
    def __init__(
        self,
        *,
        rows: list[object] | None = None,
        count_value: int = 0,
        one_row: tuple[object, ...] | None = None,
    ) -> None:
        self.rows = rows or []
        self.count_value = count_value
        self.one_row = one_row

    def filter(self, *_args: object) -> "_Query":
        return self

    def all(self) -> list[object]:
        return self.rows

    def select_from(self, *_args: object) -> "_Query":
        return self

    def outerjoin(self, *_args: object) -> "_Query":
        return self

    def group_by(self, *_args: object) -> "_Query":
        return self

    def one(self) -> tuple[object, ...]:
        assert self.one_row is not None
        return self.one_row

    def count(self) -> int:
        return self.count_value


class _Db:
    def __init__(self, *, frontier_state_count: int = 5) -> None:
        self.package_query_count = 0
        self.frontier_state_count = frontier_state_count

    def query(self, *models: object) -> _Query:
        rendered = " ".join(str(model) for model in models)
        if "count(get_urls.id)" in rendered:
            return _Query(one_row=(5, self.frontier_state_count))
        if "suppression_reason" in rendered:
            return _Query(rows=[("search-results", 1)])
        if "count(site_ai_packages.id)" in rendered:
            return _Query(one_row=(2, 1, 0))
        model = models[0]
        name = getattr(model, "__name__", "")
        if name == "GetCapture":
            return _Query(count_value=2)
        if name == "PostCapture":
            return _Query(count_value=1)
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
            "aichiver.application.platform.readiness._build_db_schema_status",
            return_value=None,
        ),
        patch(
            "aichiver.application.platform.readiness.build_artifact_storage_health",
            return_value={
                "profile": "aichiver-artifact-storage-health-v1",
                "status": "healthy",
            },
        ),
        patch(
            "aichiver.application.platform.readiness._safe_artifact_bootstrap",
            return_value={
                "profile": "aichiver-empty-artifact-bootstrap-v1",
                "status": artifact_bootstrap_status,
                "artifact_file_id": 0,
                "artifact_id": "0",
                "written_bytes": 1,
            },
        ),
    ):
        return build_readiness_snapshot(db, settings=settings)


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
        result["execution_readiness"]["checks"]["site_ai_package_registry_available"]
        is False
    )
    assert result["execution_readiness"]["status"] == "not_ready"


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
        result["execution_readiness"]["checks"]["site_ai_package_registry_available"]
        is False
    )
    assert result["execution_readiness"]["status"] == "not_ready"
