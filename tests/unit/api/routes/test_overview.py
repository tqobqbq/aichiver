from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from aichiver.api.routes.overview import operator_dashboard
from aichiver.application.platform.overview import site_ai_operator_summary


class _QueryStub:
    def __init__(self, db: "_OverviewDb", kind: str) -> None:
        self.db = db
        self.kind = kind
        self.limit_value: int | None = None

    def select_from(self, *_args: object) -> "_QueryStub":
        return self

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
        assert self.kind == "packages"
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
                len(self.db.packages),
                sum(package.is_active for package in self.db.packages),
                sum(not package.is_active for package in self.db.packages),
            )
            for package in self.db.packages
        ]
        return rows if self.limit_value is None else rows[: self.limit_value]

    def one(self) -> tuple[int, int, int]:
        assert self.kind == "frontier"
        return (
            len(self.db.frontier),
            sum(row.state.suppression_reason is not None for row in self.db.frontier),
            sum(
                row.state.last_processing_error_kind is not None
                for row in self.db.frontier
            ),
        )


class _OverviewDb:
    def __init__(
        self,
        *,
        packages: list[object],
        domains: list[object],
        frontier: list[object],
        jobs: int = 0,
    ) -> None:
        self.packages = packages
        self.domains = domains
        self.frontier = frontier
        self.jobs = jobs
        self.query_count = 0

    def query(self, *models: object) -> _QueryStub:
        self.query_count += 1
        kind = (
            "packages"
            if any(
                getattr(model, "__name__", "") == "SiteAiPackage" for model in models
            )
            else "frontier"
        )
        return _QueryStub(self, kind)


def _fixture_db() -> _OverviewDb:
    packages = [
        SimpleNamespace(id=7, is_active=False, updated_at=None),
        SimpleNamespace(id=6, is_active=True, updated_at=None),
        SimpleNamespace(id=0, is_active=True, updated_at=None),
    ]
    domains = [
        SimpleNamespace(
            id=9,
            apex_hostname="waiting.example",
            success_count=1,
            failure_count=2,
            site_ai_package_id=6,
            pending_site_ai_package_id=7,
            site_ai_package_waiting=True,
        ),
        SimpleNamespace(
            id=8,
            apex_hostname="active.example",
            success_count=3,
            failure_count=0,
            site_ai_package_id=6,
            pending_site_ai_package_id=None,
            site_ai_package_waiting=False,
        ),
    ]
    frontier = [
        SimpleNamespace(
            id=12,
            is_https=True,
            path="/a",
            full_domain=SimpleNamespace(subdomain=None),
            apex_domain=SimpleNamespace(apex_hostname="active.example"),
            state=SimpleNamespace(
                topic_score=80,
                last_processing_error_kind=None,
                processing_consecutive_failures=0,
                suppression_reason=None,
            ),
        ),
        SimpleNamespace(
            id=11,
            is_https=True,
            path="/b",
            full_domain=SimpleNamespace(subdomain=None),
            apex_domain=SimpleNamespace(apex_hostname="waiting.example"),
            state=SimpleNamespace(
                topic_score=40,
                last_processing_error_kind="timeout",
                processing_consecutive_failures=1,
                suppression_reason="manual",
            ),
        ),
        SimpleNamespace(
            id=10,
            is_https=True,
            path="/c",
            full_domain=SimpleNamespace(subdomain=None),
            apex_domain=SimpleNamespace(apex_hostname="retained.example"),
            state=SimpleNamespace(
                topic_score=10,
                last_processing_error_kind=None,
                processing_consecutive_failures=0,
                suppression_reason=None,
            ),
        ),
    ]
    return _OverviewDb(
        packages=packages,
        domains=domains,
        frontier=frontier,
        jobs=2,
    )


def test_operator_dashboard_summarizes_fresh_runtime_and_package_bindings() -> None:
    readiness = {
        "db_schema": {
            "status": "ready",
            "current_revision": "0001_fresh_schema",
            "expected_revision": "0001_fresh_schema",
            "fingerprint": "abc",
            "reasons": [],
        },
        "execution_readiness": {
            "profile": "aichiver-execution-readiness-v1",
            "plane": "execution",
            "status": "ready",
            "reasons": ["frontier is available"],
            "checks": {"db_schema_ready": True},
        },
        "solver_adapters": {
            "selected": {"cloudflare": None, "captcha": None},
            "plugins": [
                {
                    "name": "flaresolverr",
                    "kind": "cloudflare",
                    "configured": False,
                    "enabled": False,
                }
            ],
        },
        "credential_encryption": {
            "status": "unused",
            "reason": "no_credentials_stored",
            "active_credential_count": 0,
            "key_source": None,
        },
        "storage": {
            "status": "healthy",
            "storage_backend": "LocalArtifactStorage",
            "artifact_file_row_count": 1,
            "valid_physical_pack_count": 1,
            "physical_orphan_pack_paths_count": 0,
            "missing_pack_file_ids_count": 0,
        },
    }

    with patch(
        "aichiver.api.routes.overview.build_readiness_snapshot",
        return_value=readiness,
    ):
        db = _fixture_db()
        result = operator_dashboard(db=db)

    assert result["schema"]["revision"] == "0001_fresh_schema"
    assert result["schema"]["fingerprint"] == "abc"
    assert result["execution_readiness"]["status"] == "ready"
    assert result["runtime"]["status"] == "ready"
    assert [row["primary"] for row in result["runtime"]["items"]] == [
        "Artifact storage",
    ]
    assert result["frontier"]["queue"] == {
        "total": 3,
        "eligible": 2,
        "suppressed": 1,
        "failed": 1,
    }
    assert result["site_ai"]["status_counts"] == {"active": 2, "updating": 1}
    package = next(row for row in result["site_ai"]["packages"] if row["id"] == 6)
    assert package["current_binding_count"] == 2
    assert package["pending_binding_count"] == 0
    assert db.query_count == 2


def test_operator_dashboard_uses_light_runtime_configuration_without_unknown() -> None:
    readiness = {
        "db_schema": {
            "status": "ready",
            "current_revision": "0001_fresh_schema",
            "expected_revision": "0001_fresh_schema",
            "fingerprint": "abc",
            "reasons": [],
        },
        "execution_readiness": {
            "status": "ready",
            "reasons": [],
            "checks": {"db_schema_ready": True},
        },
        "artifact_bootstrap": {"status": "ready"},
        "runtime_configuration": {
            "artifact_storage_backend": "LocalArtifactStorage",
        },
    }

    with patch(
        "aichiver.api.routes.overview.build_readiness_snapshot",
        return_value=readiness,
    ):
        result = operator_dashboard(db=_fixture_db())

    assert result["runtime"]["status"] == "ready"
    assert [item["status"] for item in result["runtime"]["items"]] == ["ready"]
    assert "deep audit" in result["runtime"]["items"][0]["secondary"]


def test_site_ai_summary_window_counts_all_packages_beyond_display_limit() -> None:
    packages = [
        SimpleNamespace(
            id=package_id,
            is_active=package_id % 3 != 0,
            updated_at=None,
        )
        for package_id in range(15, 0, -1)
    ]
    db = _OverviewDb(packages=packages, domains=[], frontier=[])

    result = site_ai_operator_summary(db)  # type: ignore[arg-type]

    assert result["total"] == 15
    assert result["status_counts"] == {"active": 10, "updating": 5}
    assert len(result["packages"]) == 8
    assert db.query_count == 1
