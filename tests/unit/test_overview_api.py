from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_overview import system_overview


def test_overview_route_exists() -> None:
    assert callable(system_overview)


def test_system_overview_uses_runtime_frontier_projection_counts_and_recent_items() -> None:
    script_row = SimpleNamespace(
        id=5,
        script_path="/scripts/example.py",
        status=SimpleNamespace(value="validated"),
        is_active=True,
    )
    domain_row = SimpleNamespace(
        id=7,
        apex_hostname="example.com",
        success_count=2,
        failure_count=1,
        cooldown_until=None,
    )
    trial_row = SimpleNamespace(
        id=9,
        script_id=5,
        capture_kind="get",
        success=True,
        self_validation_passed=True,
        created_at=None,
    )
    projected = SimpleNamespace(
        frontier_id=12,
        url=SimpleNamespace(id=12),
        hints=SimpleNamespace(reason_tags=("content", "new-candidate")),
        status="queued",
        attempt_count=0,
    )

    counts = {
        "CrawlerScript": 3,
        "ApexDomain": 4,
        "GetCapture": 5,
        "PostCapture": 6,
        "DomainRoutePackage": 0,
        "RoutePackageTrialRun": 0,
    }
    recents = {
        "CrawlerScript": [script_row],
        "ApexDomain": [domain_row],
        "ScriptTrial": [trial_row],
        "DomainRoutePackage": [],
        "RoutePackageTrialRun": [],
    }

    class QueryStub:
        def __init__(self, model_name: str):
            self.model_name = model_name

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, value: int):
            self._limit = value
            return self

        def all(self):
            return recents.get(self.model_name, [])

        def count(self):
            return counts[self.model_name]

    db = MagicMock()
    db.query.side_effect = lambda model: QueryStub(model.__name__)

    with patch(
        "webarchiver.api.routes_overview.service.frontier_runner.project_frontier",
        return_value=[projected],
    ) as mock_project:
        result = system_overview(db=db)

    assert result == {
        "counts": {
            "scripts": 3,
            "apex_domains": 4,
            "frontier_items": 1,
            "get_captures": 5,
            "post_captures": 6,
            "route_packages": 0,
            "route_package_trial_runs": 0,
        },
        "recent": {
            "scripts": [
                {
                    "id": 5,
                    "script_path": "/scripts/example.py",
                    "status": "validated",
                    "is_active": True,
                }
            ],
            "domains": [
                {
                    "id": 7,
                    "apex_hostname": "example.com",
                    "success_count": 2,
                    "failure_count": 1,
                    "cooldown_until": None,
                }
            ],
            "frontier": [
                {
                    "id": 12,
                    "url_id": 12,
                    "status": "queued",
                    "attempt_count": 0,
                    "reason": "content,new-candidate",
                }
            ],
            "trials": [
                {
                    "id": 9,
                    "script_id": 5,
                    "capture_kind": "get",
                    "success": True,
                    "self_validation_passed": True,
                    "created_at": None,
                }
            ],
            "route_packages": [],
            "route_package_trial_runs": [],
        },
        "governance": {
            "active_script_count": 1,
            "status_counts": {
                "trial": 0,
                "validated": 1,
                "active": 0,
            },
            "active_route_package_count": 0,
            "route_package_status_counts": {
                "draft": 0,
                "validated": 0,
                "trial": 0,
                "active": 0,
                "disabled": 0,
                "rejected": 0,
                "rolled_back": 0,
            },
            "route_package_trial_status_counts": {
                "running": 0,
                "promoted": 0,
                "rejected": 0,
            },
        },
    }
    mock_project.assert_called_once_with(db, limit=10, include_suppressed=False)


def test_system_overview_limits_recent_scripts_but_summarizes_all_scripts_for_governance() -> None:
    recent_scripts = [
        SimpleNamespace(
            id=script_id,
            script_path=f"/scripts/{script_id}.py",
            status=SimpleNamespace(value="validated" if script_id >= 8 else "active"),
            is_active=script_id < 8,
        )
        for script_id in range(12, 2, -1)
    ]
    all_scripts = recent_scripts + [
        SimpleNamespace(id=2, script_path="/scripts/2.py", status=SimpleNamespace(value="trial"), is_active=False),
        SimpleNamespace(id=1, script_path="/scripts/1.py", status=SimpleNamespace(value="validated"), is_active=True),
    ]

    counts = {
        "CrawlerScript": len(all_scripts),
        "ApexDomain": 0,
        "GetCapture": 0,
        "PostCapture": 0,
        "DomainRoutePackage": 0,
        "RoutePackageTrialRun": 0,
    }
    recents = {
        "ApexDomain": [],
        "ScriptTrial": [],
        "DomainRoutePackage": [],
        "RoutePackageTrialRun": [],
    }

    class QueryStub:
        def __init__(self, model_name: str):
            self.model_name = model_name
            self._limit: int | None = None

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, value: int):
            self._limit = value
            return self

        def all(self):
            if self.model_name == "CrawlerScript":
                return recent_scripts if self._limit == 10 else all_scripts
            return recents.get(self.model_name, [])

        def count(self):
            return counts[self.model_name]

    db = MagicMock()
    db.query.side_effect = lambda model: QueryStub(model.__name__)

    with patch(
        "webarchiver.api.routes_overview.service.frontier_runner.project_frontier",
        return_value=[],
    ):
        result = system_overview(db=db)

    assert result["counts"]["scripts"] == 12
    assert [row["id"] for row in result["recent"]["scripts"]] == [12, 11, 10, 9, 8, 7, 6, 5, 4, 3]
    assert len(result["recent"]["scripts"]) == 10
    assert result["governance"] == {
        "active_script_count": 6,
        "status_counts": {
            "trial": 1,
            "validated": 6,
            "active": 5,
        },
        "active_route_package_count": 0,
        "route_package_status_counts": {
            "draft": 0,
            "validated": 0,
            "trial": 0,
            "active": 0,
            "disabled": 0,
            "rejected": 0,
            "rolled_back": 0,
        },
        "route_package_trial_status_counts": {
            "running": 0,
            "promoted": 0,
            "rejected": 0,
        },
    }


def test_system_overview_includes_script_status_summary() -> None:
    script_rows = [
        SimpleNamespace(id=1, script_path="/scripts/a.py", status=SimpleNamespace(value="trial"), is_active=False),
        SimpleNamespace(id=2, script_path="/scripts/b.py", status=SimpleNamespace(value="validated"), is_active=False),
        SimpleNamespace(id=3, script_path="/scripts/c.py", status=SimpleNamespace(value="active"), is_active=True),
    ]

    counts = {
        "CrawlerScript": 3,
        "ApexDomain": 0,
        "GetCapture": 0,
        "PostCapture": 0,
        "DomainRoutePackage": 0,
        "RoutePackageTrialRun": 0,
    }
    recents = {
        "CrawlerScript": script_rows,
        "ApexDomain": [],
        "ScriptTrial": [],
        "DomainRoutePackage": [],
        "RoutePackageTrialRun": [],
    }

    class QueryStub:
        def __init__(self, model_name: str):
            self.model_name = model_name

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, _value: int):
            return self

        def all(self):
            return recents.get(self.model_name, [])

        def count(self):
            return counts[self.model_name]

    db = MagicMock()
    db.query.side_effect = lambda model: QueryStub(model.__name__)

    with patch(
        "webarchiver.api.routes_overview.service.frontier_runner.project_frontier",
        return_value=[],
    ):
        result = system_overview(db=db)

    assert result["governance"] == {
        "active_script_count": 1,
        "status_counts": {
            "trial": 1,
            "validated": 1,
            "active": 1,
        },
        "active_route_package_count": 0,
        "route_package_status_counts": {
            "draft": 0,
            "validated": 0,
            "trial": 0,
            "active": 0,
            "disabled": 0,
            "rejected": 0,
            "rolled_back": 0,
        },
        "route_package_trial_status_counts": {
            "running": 0,
            "promoted": 0,
            "rejected": 0,
        },
    }


def test_system_overview_includes_route_package_governance_and_recent_trial_runs() -> None:
    route_package_rows = [
        SimpleNamespace(
            id=11,
            apex_domain_id=7,
            folder_id=3,
            status="active",
            version=2,
            reviewed_at=None,
            review_note="accepted",
            enabled_at=None,
            disabled_at=None,
            created_at=None,
        ),
        SimpleNamespace(
            id=10,
            apex_domain_id=7,
            folder_id=2,
            status="trial",
            version=1,
            reviewed_at=None,
            review_note=None,
            enabled_at=None,
            disabled_at=None,
            created_at=None,
        ),
    ]
    trial_run_rows = [
        SimpleNamespace(
            id=21,
            package_id=11,
            status=SimpleNamespace(value="promoted"),
            schema_name="pkg_11_trial_21",
            artifact_namespace="route-packages/11/trials/21",
            max_trial_urls=10,
            executed_url_count=8,
            successful_url_count=8,
            failed_url_count=0,
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            promotion_policy="promote_all",
            promoted_schema_name="pkg_11_v2",
            review_note="accepted",
            promoted_at=None,
            rejected_at=None,
            created_at=None,
            updated_at=None,
        ),
        SimpleNamespace(
            id=20,
            package_id=10,
            status=SimpleNamespace(value="running"),
            schema_name="pkg_10_trial_20",
            artifact_namespace="route-packages/10/trials/20",
            max_trial_urls=5,
            executed_url_count=2,
            successful_url_count=1,
            failed_url_count=1,
            acceptance_status="needs_review",
            acceptance_reason="mixed_trial_results",
            promotion_policy="promote_all",
            promoted_schema_name=None,
            review_note=None,
            promoted_at=None,
            rejected_at=None,
            created_at=None,
            updated_at=None,
        ),
    ]
    counts = {
        "CrawlerScript": 0,
        "ApexDomain": 0,
        "GetCapture": 0,
        "PostCapture": 0,
        "DomainRoutePackage": 2,
        "RoutePackageTrialRun": 2,
    }
    recents = {
        "CrawlerScript": [],
        "ApexDomain": [],
        "ScriptTrial": [],
        "DomainRoutePackage": route_package_rows,
        "RoutePackageTrialRun": trial_run_rows,
    }

    class QueryStub:
        def __init__(self, model_name: str):
            self.model_name = model_name

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, _value: int):
            return self

        def all(self):
            return recents.get(self.model_name, [])

        def count(self):
            return counts[self.model_name]

    db = MagicMock()
    db.query.side_effect = lambda model: QueryStub(model.__name__)

    with patch(
        "webarchiver.api.routes_overview.service.frontier_runner.project_frontier",
        return_value=[],
    ):
        result = system_overview(db=db)

    assert result["counts"]["route_packages"] == 2
    assert result["counts"]["route_package_trial_runs"] == 2
    assert result["recent"]["route_packages"] == [
        {
            "id": 11,
            "apex_domain_id": 7,
            "folder_id": 3,
            "status": "active",
            "version": 2,
            "reviewed_at": None,
            "review_note": "accepted",
            "enabled_at": None,
            "disabled_at": None,
            "created_at": None,
        },
        {
            "id": 10,
            "apex_domain_id": 7,
            "folder_id": 2,
            "status": "trial",
            "version": 1,
            "reviewed_at": None,
            "review_note": None,
            "enabled_at": None,
            "disabled_at": None,
            "created_at": None,
        },
    ]
    assert result["recent"]["route_package_trial_runs"] == [
        {
            "id": 21,
            "package_id": 11,
            "status": "promoted",
            "schema_name": "pkg_11_trial_21",
            "artifact_namespace": "route-packages/11/trials/21",
            "max_trial_urls": 10,
            "executed_url_count": 8,
            "successful_url_count": 8,
            "failed_url_count": 0,
            "acceptance_status": "accepted",
            "acceptance_reason": "all_trials_succeeded",
            "promotion_policy": "promote_all",
            "promoted_schema_name": "pkg_11_v2",
            "review_note": "accepted",
            "promoted_at": None,
            "rejected_at": None,
            "created_at": None,
            "updated_at": None,
        },
        {
            "id": 20,
            "package_id": 10,
            "status": "running",
            "schema_name": "pkg_10_trial_20",
            "artifact_namespace": "route-packages/10/trials/20",
            "max_trial_urls": 5,
            "executed_url_count": 2,
            "successful_url_count": 1,
            "failed_url_count": 1,
            "acceptance_status": "needs_review",
            "acceptance_reason": "mixed_trial_results",
            "promotion_policy": "promote_all",
            "promoted_schema_name": None,
            "review_note": None,
            "promoted_at": None,
            "rejected_at": None,
            "created_at": None,
            "updated_at": None,
        },
    ]
    assert result["governance"]["active_route_package_count"] == 1
    assert result["governance"]["route_package_status_counts"] == {
        "draft": 0,
        "validated": 0,
        "trial": 1,
        "active": 1,
        "disabled": 0,
        "rejected": 0,
        "rolled_back": 0,
    }
    assert result["governance"]["route_package_trial_status_counts"] == {
        "running": 1,
        "promoted": 1,
        "rejected": 0,
    }
