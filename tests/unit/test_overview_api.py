from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_overview import operator_dashboard, system_overview


def test_overview_route_exists() -> None:
    assert callable(system_overview)
    assert callable(operator_dashboard)


class _QueryStub:
    def __init__(self, rows=None, count_value: int = 0, recent_rows=None):
        self.rows = rows or []
        self.recent_rows = recent_rows if recent_rows is not None else self.rows
        self.count_value = count_value
        self._limited = False

    def filter(self, *_args, **_kwargs):
        return self

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, _value: int):
        self._limited = True
        return self

    def all(self):
        return self.recent_rows if self._limited else self.rows

    def count(self):
        return self.count_value


def _overview_db(*, scripts=(), recent_scripts=None, domains=(), frontier=(), trials=(), counts=None):
    counts = counts or {}

    def query(model):
        name = model.__name__
        if name == "CrawlerScript":
            return _QueryStub(
                rows=list(scripts),
                recent_rows=list(recent_scripts) if recent_scripts is not None else list(scripts),
                count_value=counts.get("CrawlerScript", len(scripts)),
            )
        if name == "ApexDomain":
            return _QueryStub(rows=list(domains), count_value=counts.get("ApexDomain", len(domains)))
        if name == "GetUrl":
            return _QueryStub(rows=list(frontier), count_value=counts.get("GetUrl", len(frontier)))
        if name == "ScriptTrial":
            return _QueryStub(rows=list(trials))
        return _QueryStub(count_value=counts.get(name, 0))

    db = MagicMock()
    db.query.side_effect = query
    return db


def test_system_overview_reports_frontier_counts_and_recent_items() -> None:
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
    frontier_row = SimpleNamespace(
        id=12,
        original_url="https://example.com/a",
        topic_score=80,
        last_error_kind=None,
        consecutive_failures=0,
    )
    db = _overview_db(
        scripts=[script_row],
        domains=[domain_row],
        frontier=[frontier_row],
        trials=[trial_row],
        counts={"CrawlerScript": 3, "ApexDomain": 4, "GetUrl": 12, "GetCapture": 5, "PostCapture": 6},
    )

    result = system_overview(db=db)

    assert result == {
        "counts": {
            "scripts": 3,
            "apex_domains": 4,
            "frontier_items": 12,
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
                    "url": "https://example.com/a",
                    "topic_score": 80,
                    "last_error_kind": None,
                    "consecutive_failures": 0,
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
    db = _overview_db(
        scripts=all_scripts,
        recent_scripts=recent_scripts,
        counts={"CrawlerScript": len(all_scripts)},
    )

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
    db = _overview_db(scripts=script_rows, counts={"CrawlerScript": 3})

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
    package = SimpleNamespace(
        id=6,
        apex_hostname="example.com",
        status="candidate",
        consecutive_successes=10,
        production_success_count=0,
        reviewed_at=None,
    )

    def query(model):
        name = model.__name__
        if name == "SiteAiPackage":
            return _QueryStub(rows=[package])
        if name == "GetUrl":
            return _QueryStub(count_value=3)
        return _QueryStub()

    db = MagicMock()
    db.query.side_effect = query
    readiness = {
        "db_schema": {
            "status": "ready",
            "current_revision": "0100_drop_crawl_plans_due_index",
            "expected_revision": "0100_drop_crawl_plans_due_index",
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
            "active_artifact_count": 1,
            "valid_physical_pack_count": 1,
            "physical_orphan_pack_paths_count": 0,
            "missing_reference_file_ids_count": 0,
        },
    }

    with (
        patch("webarchiver.api.routes_overview.build_readiness_snapshot", return_value=readiness),
        patch(
            "webarchiver.api.routes_overview.service.frontier_runner.runtime_frontier_queue_status",
            return_value={"queue_size": 1, "round_number": 2},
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
    assert runtime_items["Artifact storage"]["secondary"] == (
        "LocalArtifactStorage / 1 active artifacts / 1 valid packs / "
        "0 physical orphan packs / 0 missing referenced packs"
    )
    assert result["frontier"]["queue"] == {"total": 3, "eligible": 0, "suppressed": 3, "failed": 3}
    assert result["frontier"]["runtime_queue"] == {"queue_size": 1, "round_number": 2}
    assert result["site_ai"]["status_counts"] == {"candidate": 1}
    assert "handoff" not in result
