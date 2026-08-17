from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from webarchiver.api.routes_overview import operator_dashboard


class _QueryStub:
    def __init__(self, model_name: str, rows: list[object]) -> None:
        self.model_name = model_name
        self.rows = rows
        self.conditions: list[object] = []
        self.limit_value: int | None = None

    def filter(self, *conditions: object) -> "_QueryStub":
        self.conditions.extend(conditions)
        return self

    def join(self, *_args: object) -> "_QueryStub":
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
        subject = row[0] if isinstance(row, tuple) else row
        for condition in self.conditions:
            text = str(condition)
            state = (
                row[1]
                if isinstance(row, tuple)
                and len(row) >= 2
                and "get_url_states." in text
                else subject
            )
            if "site_ai_package_waiting IS true" in text and not getattr(
                subject, "site_ai_package_waiting", False
            ):
                return False
            if (
                "suppression_reason IS NULL" in text
                and getattr(state, "suppression_reason", None) is not None
            ):
                return False
            if (
                "suppression_reason IS NOT NULL" in text
                and getattr(state, "suppression_reason", None) is None
            ):
                return False
            if (
                "last_error_kind IS NOT NULL" in text
                and getattr(state, "last_error_kind", None) is None
            ):
                return False
            if "apex_domains.site_ai_package_id =" in text:
                expected = getattr(getattr(condition, "right", None), "value", None)
                if getattr(subject, "site_ai_package_id", None) != expected:
                    return False
            if "apex_domains.pending_site_ai_package_id =" in text:
                expected = getattr(getattr(condition, "right", None), "value", None)
                if getattr(subject, "pending_site_ai_package_id", None) != expected:
                    return False
        return True


class _OverviewDb:
    def __init__(
        self,
        *,
        packages: list[object],
        domains: list[object],
        frontier: list[object],
        jobs: int = 0,
    ) -> None:
        self.rows = {
            "SiteAiPackage": packages,
            "ApexDomain": domains,
            "GetUrl": frontier,
            "GetUrlState": [row.state for row in frontier],
            "LlmJob": [object() for _ in range(jobs)],
        }

    def query(self, *models: object) -> _QueryStub:
        model_names = tuple(getattr(model, "__name__", "") for model in models)
        rows = list(self.rows.get(model_names[0], [])) if model_names else []
        if model_names == ("GetUrl", "GetUrlState", "FullDomain", "ApexDomain"):
            rows = [(row, row.state, row.full_domain, row.apex_domain) for row in rows]
        elif model_names == ("GetUrl", "FullDomain", "ApexDomain"):
            rows = [(row, row.full_domain, row.apex_domain) for row in rows]
        return _QueryStub(",".join(model_names), rows)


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
                last_error_kind=None,
                consecutive_failures=0,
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
                last_error_kind="timeout",
                consecutive_failures=1,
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
                last_error_kind=None,
                consecutive_failures=0,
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
            "artifact_file_row_count": 1,
            "valid_physical_pack_count": 1,
            "physical_orphan_pack_paths_count": 0,
            "missing_pack_file_ids_count": 0,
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
        "total": 3,
        "eligible": 2,
        "suppressed": 1,
        "failed": 1,
    }
    assert result["frontier"]["runtime_queue"] == {}
    assert result["site_ai"]["status_counts"] == {"active": 2, "updating": 1}
    package = next(row for row in result["site_ai"]["packages"] if row["id"] == 6)
    assert package["current_binding_count"] == 2
    assert package["pending_binding_count"] == 0
