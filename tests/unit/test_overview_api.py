from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_overview import operator_dashboard, system_overview


def test_overview_route_exists() -> None:
    assert callable(system_overview)
    assert callable(operator_dashboard)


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
        },
        "governance": {
            "active_script_count": 1,
            "status_counts": {
                "trial": 0,
                "validated": 1,
                "active": 0,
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
    }


def test_operator_dashboard_summarizes_operator_surfaces() -> None:
    projected = SimpleNamespace(
        url=SimpleNamespace(id=31),
        hints=SimpleNamespace(priority_hint=88, reason_tags=("topic",), suppression_hint=None),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
    )
    attempt = SimpleNamespace(
        id=4,
        url_id=31,
        status="captured",
        error_kind=None,
        started_at=None,
        finished_at=None,
        result_json={"capture_kind": "get", "capture_id": 9},
    )
    package = SimpleNamespace(
        id=6,
        apex_hostname="example.com",
        status="candidate",
        consecutive_successes=10,
        production_success_count=0,
        reviewed_at=None,
    )
    handoff = SimpleNamespace(
        id=8,
        apex_domain_id=2,
        challenge_kind="cloudflare",
        status="pending",
        claimed_at=None,
        expires_at=None,
    )

    class QueryStub:
        def __init__(self, rows):
            self.rows = rows

        def filter(self, *_args, **_kwargs):
            return self

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, _value):
            return self

        def all(self):
            return self.rows

    db = MagicMock()
    db.query.side_effect = lambda model: QueryStub(
        {
            "FrontierAttempt": [attempt],
            "SiteAiPackage": [package],
            "PendingHumanChallenge": [handoff],
        }.get(model.__name__, [])
    )
    readiness = {
        "db_schema": {
            "status": "ready",
            "current_revision": "0099_final_schema",
            "expected_revision": "0099_final_schema",
            "metadata_fingerprint": "abc",
            "reasons": [],
        },
        "readiness_summary": {
            "status": "ready",
            "reasons": ["frontier projection is available"],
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
                {"name": "flaresolverr", "kind": "cloudflare", "configured": False, "enabled": False},
                {"name": "2captcha", "kind": "captcha", "configured": False, "enabled": False},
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
        "worker": {
            "status": "disabled",
            "checks": {"trial_db_role_isolation_enabled": False},
            "reasons": ["trial DB role isolation is disabled"],
        },
        "storage": {
            "status": "healthy",
            "storage_backend": "LocalArtifactStorage",
            "referenced_key_count": 1,
            "stored_key_count": 1,
            "orphan_count": 0,
            "missing_reference_count": 0,
        },
    }

    with (
        patch("webarchiver.api.routes_overview.build_readiness_snapshot", return_value=readiness),
        patch("webarchiver.api.routes_overview.service.frontier_runner.project_frontier", return_value=[projected]),
        patch(
            "webarchiver.api.routes_overview.service.frontier_runner.runtime_frontier_queue_status",
            return_value={"queue_size": 1, "durable": False},
        ),
    ):
        result = operator_dashboard(db=db)

    assert result["schema"]["status"] == "ready"
    assert result["readiness"]["status"] == "ready"
    assert result["runtime"]["status"] == "ready"
    assert [row["primary"] for row in result["runtime"]["items"]] == [
        "AI provider",
        "Outer sandbox",
        "Solver adapters",
        "Proxy pool",
        "Credential encryption",
        "Worker preflight",
        "Artifact storage",
    ]
    runtime_items = {row["primary"]: row for row in result["runtime"]["items"]}
    assert runtime_items["Outer sandbox"]["secondary"] == "none / local_process_cli / outer sandbox off / fail-closed"
    assert runtime_items["Solver adapters"]["secondary"] == "cloudflare off / captcha off / 0 configured"
    assert runtime_items["Proxy pool"]["secondary"] == "0 available / 0 enabled / 0 total / proxy_pool_disabled"
    assert runtime_items["Credential encryption"]["secondary"] == "0 stored / no_credentials_stored"
    assert result["frontier"]["queue"]["eligible"] == 1
    assert result["frontier"]["latest_attempts"] == [
        {
            "id": 4,
            "url_id": 31,
            "status": "captured",
            "error_kind": None,
            "started_at": None,
            "finished_at": None,
            "capture_kind": "get",
            "capture_id": 9,
        }
    ]
    assert result["site_ai"]["status_counts"] == {"candidate": 1}
    assert result["handoff"]["pending_count"] == 1
    assert result["handoff"]["status_counts"] == {"pending": 1}
