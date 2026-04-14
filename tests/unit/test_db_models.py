from webarchiver.db.models import Base


def test_core_tables_are_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "users" not in table_names
    assert "workspaces" not in table_names
    assert "workspace_members" not in table_names
    assert "plan_limits" not in table_names
    assert "access_tokens" not in table_names
    assert "audit_logs" not in table_names
    assert "apex_domains" in table_names
    assert "full_domains" in table_names
    assert "crawler_scripts" in table_names
    assert "script_trials" in table_names
    assert "script_routes" in table_names
    assert "scheme_codes" in table_names
    assert "request_method_codes" in table_names
    assert "content_type_codes" in table_names
    assert "get_artifacts" in table_names
    assert "post_artifacts" in table_names
    assert "urls" in table_names
    assert "get_captures" in table_names
    assert "post_captures" in table_names
    assert "crawl_frontier" in table_names
