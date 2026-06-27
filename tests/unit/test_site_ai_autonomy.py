from unittest.mock import MagicMock

from webarchiver.db.models import ApexDomain, SiteAiPackage
from webarchiver.site_ai.autonomy import apply_autonomy_resources, approve_autonomy, autonomy_resource_plan, run_autonomous_once


def test_autonomy_resource_plan_declares_isolated_schema_role_and_limits() -> None:
    package = SiteAiPackage(
        id=7,
        apex_domain_id=3,
        apex_hostname="Example.COM",
        package_path="/tmp/example",
        manifest_json={
            "autonomy": {
                "enabled": True,
                "connection_limit": 2,
                "statement_timeout_ms": 9000,
                "max_schema_bytes": 4096,
                "allowed_network_hosts": ["example.com"],
            }
        },
    )

    payload = autonomy_resource_plan(package).review_payload()

    assert payload["schema_name"] == "site_ai_example_com_7"
    assert payload["role_name"] == "site_ai_example_com_7_role"
    assert payload["connection_limit"] == 2
    assert payload["statement_timeout_ms"] == 9000
    assert payload["max_schema_bytes"] == 4096
    assert payload["network_policy"] == {"mode": "platform_fetch_only", "allowed_hosts": ["example.com"]}
    assert 'CREATE SCHEMA IF NOT EXISTS "site_ai_example_com_7"' in payload["ddl"]


def test_apply_autonomy_resources_is_explicitly_gated(monkeypatch) -> None:
    package = SiteAiPackage(id=7, apex_domain_id=3, apex_hostname="example.com", package_path="/tmp/example")
    db = type("Db", (), {"get_bind": lambda self: None})()

    monkeypatch.delenv("WEBARCHIVER_SITE_AI_APPLY_AUTONOMY_DDL", raising=False)
    result = apply_autonomy_resources(db, package=package)

    assert result["status"] == "skipped"
    assert result["reason"] == "ddl_apply_disabled"


def test_run_autonomous_once_holds_paused_apex() -> None:
    package = SiteAiPackage(id=7, apex_domain_id=3, apex_hostname="example.com", package_path="/tmp/example", status="autonomous")
    apex = ApexDomain(id=3, apex_hostname="example.com", status="paused")
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = apex
    db = MagicMock()
    db.query.return_value = query

    result = run_autonomous_once(db, package=package)

    assert result["status"] == "held"
    assert result["apex_status"] == "paused"


def test_approve_autonomy_transitions_approved_package(tmp_path) -> None:
    package = SiteAiPackage(
        id=7,
        apex_domain_id=3,
        apex_hostname="example.com",
        package_path=str(tmp_path),
        status="approved",
        manifest_json={"autonomy": {"enabled": True}},
    )
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = package
    db = MagicMock()
    db.query.return_value = query

    result = approve_autonomy(db, package_id=7, review_note="allow daemon", resource_apply={"status": "skipped"})

    assert result is package
    assert package.status == "autonomous"
    assert package.review_note == "allow daemon"
    db.flush.assert_called_once_with()
