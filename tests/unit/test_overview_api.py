from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from webarchiver.api.routes_overview import operator_dashboard, system_overview


class _QueryStub:
    def __init__(self, model_name: str, rows: list[object]) -> None:
        self.model_name = model_name
        self.rows = rows
        self.conditions: list[object] = []
        self.limit_value: int | None = None

    def filter(self, *conditions: object) -> "_QueryStub":
        self.conditions.extend(conditions)
        return self

    def order_by(self, *_args: object) -> "_QueryStub":
        return self

    def limit(self, value: int) -> "_QueryStub":
        self.limit_value = value
        return self

    def all(self) -> list[object]:
        rows = [row for row in self.rows if self._matches(row)]
        return rows if self.limit_value is None else rows[: self.limit_value]

    def count(self) -> int:
        return len(self.all())

    def _matches(self, row: object) -> bool:
        for condition in self.conditions:
            text = str(condition)
            if "is_deleted IS false" in text and getattr(row, "is_deleted", False):
                return False
            if "site_ai_package_waiting IS true" in text and not getattr(
                row, "site_ai_package_waiting", False
            ):
                return False
            if "suppression_reason IS NULL" in text and getattr(
                row, "suppression_reason", None
            ) is not None:
                return False
            if "suppression_reason IS NOT NULL" in text and getattr(
                row, "suppression_reason", None
            ) is None:
                return False
            if "last_error_kind IS NOT NULL" in text and getattr(
                row, "last_error_kind", None
            ) is None:
                return False
            if "apex_domains.site_ai_package_id =" in text:
                expected = getattr(getattr(condition, "right", None), "value", None)
                if getattr(row, "site_ai_package_id", None) != expected:
                    return False
            if "apex_domains.pending_site_ai_package_id =" in text:
                expected = getattr(getattr(condition, "right", None), "value", None)
                if getattr(row, "pending_site_ai_package_id", None) != expected:
                    return False
        return True


class _OverviewDb:
    def __init__(
        self,
        *,
        packages: list[object],
        domains: list[object],
        frontier: list[object],
        get_captures: int = 0,
        post_captures: int = 0,
        jobs: int = 0,
    ) -> None:
        self.rows = {
            "SiteAiPackage": packages,
            "ApexDomain": domains,
            "GetUrl": frontier,
            "GetCapture": [object() for _ in range(get_captures)],
            "PostCapture": [object() for _ in range(post_captures)],
            "LlmJob": [object() for _ in range(jobs)],
        }

    def query(self, model: object) -> _QueryStub:
        return _QueryStub(getattr(model, "__name__", ""), list(self.rows.get(getattr(model, "__name__", ""), [])))


def _fixture_db() -> _OverviewDb:
    packages = [
        SimpleNamespace(id=7, status="updating", updated_at=None),
        SimpleNamespace(id=6, status="active", updated_at=None),
        SimpleNamespace(id=0, status="active", updated_at=None),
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
            is_deleted=False,
        ),
        SimpleNamespace(
            id=8,
            apex_hostname="active.example",
            success_count=3,
            failure_count=0,
            site_ai_package_id=6,
            pending_site_ai_package_id=None,
            site_ai_package_waiting=False,
            is_deleted=False,
        ),
    ]
    frontier = [
        SimpleNamespace(
            id=12,
            original_url="https://active.example/a",
            topic_score=80,
            last_error_kind=None,
            consecutive_failures=0,
            suppression_reason=None,
            is_deleted=False,
        ),
        SimpleNamespace(
            id=11,
            original_url="https://waiting.example/b",
            topic_score=40,
            last_error_kind="timeout",
            consecutive_failures=1,
            suppression_reason="manual",
            is_deleted=False,
        ),
        SimpleNamespace(
            id=10,
            original_url="https://deleted.example/c",
            topic_score=10,
            last_error_kind=None,
            consecutive_failures=0,
            suppression_reason=None,
            is_deleted=True,
        ),
    ]
    return _OverviewDb(
        packages=packages,
        domains=domains,
        frontier=frontier,
        get_captures=5,
        post_captures=6,
        jobs=2,
    )


def test_system_overview_reports_fresh_package_and_routing_state() -> None:
    result = system_overview(db=_fixture_db())

    assert result["counts"] == {
        "site_ai_packages": 3,
        "unfinished_site_ai_jobs": 2,
        "apex_domains": 2,
        "frontier_items": 2,
        "get_captures": 5,
        "post_captures": 6,
    }
    assert result["recent"]["packages"] == [
        {"id": 7, "status": "updating"},
        {"id": 6, "status": "active"},
        {"id": 0, "status": "active"},
    ]
    assert result["recent"]["frontier"] == [
        {
            "id": 12,
            "url_id": 12,
            "url": "https://active.example/a",
            "topic_score": 80,
            "last_error_kind": None,
            "consecutive_failures": 0,
        }
    ]
    assert result["governance"] == {
        "active_package_count": 2,
        "updating_package_count": 1,
        "waiting_apex_count": 1,
        "unfinished_job_count": 2,
    }


def test_system_overview_limits_recent_packages_without_losing_totals() -> None:
    packages = [
        SimpleNamespace(id=identifier, status="active", updated_at=None)
        for identifier in range(15, -1, -1)
    ]
    result = system_overview(
        db=_OverviewDb(packages=packages, domains=[], frontier=[])
    )

    assert result["counts"]["site_ai_packages"] == 16
    assert [row["id"] for row in result["recent"]["packages"]] == list(range(15, 5, -1))
    assert result["governance"]["active_package_count"] == 16


def test_operator_dashboard_summarizes_fresh_runtime_and_package_bindings() -> None:
    readiness = {
        "db_schema": {
            "status": "ready",
            "current_revision": "0001_fresh_schema",
            "expected_revision": "0001_fresh_schema",
            "metadata_fingerprint": "abc",
            "reasons": [],
        },
        "readiness_summary": {
            "status": "ready",
            "reasons": ["frontier is available"],
            "checks": {"db_schema_ready": True},
        },
        "ai_provider": {
            "status": "configured",
            "provider_name": "codex",
            "transport": "cli",
            "binary": "codex",
            "binary_path": "/usr/bin/codex",
        },
        "sandbox_provider": {
            "status": "configured",
            "provider": "none",
            "runtime_boundary": "local_process_cli",
            "outer_sandbox_enabled": False,
            "fail_closed": True,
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
        "proxy_pool": {
            "status": "disabled",
            "reason": "proxy_pool_disabled",
            "available_count": 0,
            "enabled_count": 0,
            "total_count": 0,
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
            "active_artifact_count": 1,
            "valid_physical_pack_count": 1,
            "physical_orphan_pack_paths_count": 0,
            "missing_reference_file_ids_count": 0,
        },
    }

    with patch(
        "webarchiver.api.routes_overview.build_readiness_snapshot",
        return_value=readiness,
    ):
        result = operator_dashboard(db=_fixture_db())

    assert result["schema"]["revision"] == "0001_fresh_schema"
    assert result["readiness"]["status"] == "ready"
    assert result["runtime"]["status"] == "ready"
    assert [row["primary"] for row in result["runtime"]["items"]] == [
        "AI provider",
        "Outer sandbox",
        "Solver adapters",
        "Proxy pool",
        "Credential encryption",
        "Artifact storage",
    ]
    assert result["frontier"]["queue"] == {
        "total": 2,
        "eligible": 1,
        "suppressed": 1,
        "failed": 1,
    }
    assert result["frontier"]["runtime_queue"] == {}
    assert result["site_ai"]["status_counts"] == {"active": 2, "updating": 1}
    package = next(row for row in result["site_ai"]["packages"] if row["id"] == 6)
    assert package["current_binding_count"] == 2
    assert package["pending_binding_count"] == 0
