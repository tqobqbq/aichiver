from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

from aichiver.api.overview import operator_dashboard
from aichiver.application.platform.display_counts import DisplayCounts
from aichiver.application.platform.overview import (
    SITE_AI_PACKAGE_ROW_LIMIT,
    site_ai_package_rows,
)

_READY_SCHEMA = {
    "status": "ready",
    "current_revision": "0001_fresh_schema",
    "expected_revision": "0001_fresh_schema",
    "reasons": [],
}
_LIGHT_READINESS = {
    "db_schema": _READY_SCHEMA,
    "execution_readiness": {
        "status": "ready",
        "reasons": ["execution is ready"],
        "checks": {"db_schema_ready": True},
    },
}


class _CountsCache:
    def __init__(self, counts: DisplayCounts) -> None:
        self.counts = counts
        self.reads: list[bool] = []

    def read(self, _db: object, *, refresh: bool = False) -> DisplayCounts:
        self.reads.append(refresh)
        return self.counts


def _counts() -> DisplayCounts:
    return DisplayCounts(
        computed_at=datetime(2026, 9, 19, 12, tzinfo=UTC),
        frontier_total=3,
        frontier_suppressed=1,
        frontier_failed=1,
        package_total=3,
        active_package_count=2,
        updating_package_count=1,
        waiting_apex_count=1,
        unfinished_job_count=2,
    )


def _request(cache: _CountsCache) -> SimpleNamespace:
    resources = SimpleNamespace(display_counts=cache, script_resources=SimpleNamespace(storage=None))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(resources=resources)))


def _fixture_db():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from aichiver.db.models import Base, SiteAiPackage, ApexDomain, LlmJob
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[model.__table__ for model in (SiteAiPackage, ApexDomain, LlmJob)])
    db = Session(engine)
    db.add_all([SiteAiPackage(id=i, current_commit_oid="a" * 40 if i else None) for i in (0, 6, 7)])
    db.add_all([ApexDomain(id=i, apex_hostname=f"example{i}.com", site_ai_package_id=6) for i in (8, 9)])
    db.add(LlmJob(apex_domain_id=9, target_package_id=7, operation="reuse", state="generating"))
    db.commit()
    return db


def test_operator_dashboard_joins_live_readiness_with_shared_display_counts() -> None:
    cache = _CountsCache(_counts())
    db = _fixture_db()

    with patch(
        "aichiver.api.overview.build_readiness_snapshot",
        return_value=_LIGHT_READINESS,
    ):
        result = operator_dashboard(request=_request(cache), db=db)  # type: ignore[arg-type]

    assert result["schema"]["revision"] == "0001_fresh_schema"
    assert result["execution_readiness"]["status"] == "ready"
    assert result["counts"] == {
        "computed_at": 1_789_819_200,
        "frontier": {"total": 3, "eligible": 2, "suppressed": 1, "failed": 1},
        "site_ai_packages": {
            "total": 3,
            "active": 2,
            "updating": 1,
            "waiting_apex": 1,
        },
        "llm_jobs": {"unfinished": 2},
    }
    package = next(row for row in result["site_ai"]["packages"] if row["id"] == 6)
    assert package["current_binding_count"] == 2
    assert package["pending_binding_count"] == 0
    assert cache.reads == [False]


def test_operator_dashboard_forwards_an_explicit_refresh_to_the_cache() -> None:
    cache = _CountsCache(_counts())

    with patch(
        "aichiver.api.overview.build_readiness_snapshot",
        return_value=_LIGHT_READINESS,
    ):
        operator_dashboard(
            request=_request(cache),  # type: ignore[arg-type]
            refresh=True,
            db=_fixture_db(),
        )

    assert cache.reads == [True]


def test_site_ai_package_rows_list_the_newest_packages_without_scale_counts() -> None:
    from aichiver.db.models import SiteAiPackage
    db = _fixture_db()
    db.add_all([SiteAiPackage(id=i, current_commit_oid="a" * 40 if i % 3 else None)
                for i in range(8, 16)])
    db.commit()

    rows = site_ai_package_rows(db)  # type: ignore[arg-type]

    assert len(rows) == SITE_AI_PACKAGE_ROW_LIMIT
    assert rows[0] == {
        "id": 15,
        "status": "unavailable",
        "current_binding_count": 0,
        "pending_binding_count": 0,
    }
