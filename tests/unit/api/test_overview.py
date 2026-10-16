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


class _QueryStub:
    def __init__(self, db: "_OverviewDb") -> None:
        self.db = db
        self.limit_value: int | None = None

    def outerjoin(self, *_args: object) -> "_QueryStub":
        return self

    def group_by(self, *_args: object) -> "_QueryStub":
        return self

    def order_by(self, *_args: object) -> "_QueryStub":
        return self

    def limit(self, value: int) -> "_QueryStub":
        self.limit_value = value
        return self

    def all(self) -> list[object]:
        rows = [
            (
                package,
                sum(
                    domain.site_ai_package_id == package.id
                    for domain in self.db.domains
                ),
                sum(
                    domain.pending_site_ai_package_id == package.id
                    for domain in self.db.domains
                ),
            )
            for package in self.db.packages
        ]
        return rows if self.limit_value is None else rows[: self.limit_value]


class _OverviewDb:
    def __init__(
        self,
        *,
        packages: list[object],
        domains: list[object] | None = None,
    ) -> None:
        self.packages = packages
        self.domains = domains or []
        self.query_count = 0

    def query(self, *_models: object) -> _QueryStub:
        self.query_count += 1
        return _QueryStub(self)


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


def _fixture_db() -> _OverviewDb:
    packages = [
        SimpleNamespace(id=7, is_active=False),
        SimpleNamespace(id=6, is_active=True),
        SimpleNamespace(id=0, is_active=True),
    ]
    domains = [
        SimpleNamespace(id=9, site_ai_package_id=6, pending_site_ai_package_id=7),
        SimpleNamespace(id=8, site_ai_package_id=6, pending_site_ai_package_id=None),
    ]
    return _OverviewDb(packages=packages, domains=domains)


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
    assert db.query_count == 1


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
    packages = [SimpleNamespace(id=package_id, is_active=package_id % 3 != 0) for package_id in range(15, 0, -1)]
    db = _OverviewDb(packages=packages)

    rows = site_ai_package_rows(db)  # type: ignore[arg-type]

    assert len(rows) == SITE_AI_PACKAGE_ROW_LIMIT
    assert rows[0] == {
        "id": 15,
        "status": "active" if 15 % 3 else "updating",
        "current_binding_count": 0,
        "pending_binding_count": 0,
    }
    assert db.query_count == 1
