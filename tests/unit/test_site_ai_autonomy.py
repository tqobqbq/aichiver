from webarchiver.db.models import SiteAiPackage
from webarchiver.site_ai.autonomy import autonomy_resource_plan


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
