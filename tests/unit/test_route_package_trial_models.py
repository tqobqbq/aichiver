from webarchiver.db.models import Base


def test_route_package_trial_runs_table_contract() -> None:
    table = Base.metadata.tables["route_package_trial_runs"]
    assert set(table.columns.keys()) == {
        "id",
        "package_id",
        "status",
        "schema_name",
        "artifact_namespace",
        "max_trial_urls",
        "executed_url_count",
        "successful_url_count",
        "failed_url_count",
        "acceptance_status",
        "acceptance_reason",
        "promotion_policy",
        "promoted_schema_name",
        "review_note",
        "promoted_at",
        "rejected_at",
        "created_at",
        "updated_at",
    }
    assert table.columns["status"].type.enums == ["running", "promoted", "rejected"]
    assert "ix_rp_trial_runs_package_status" in {idx.name for idx in table.indexes}
    fk_targets = {str(fk.target_fullname) for fk in table.columns["package_id"].foreign_keys}
    assert fk_targets == {"domain_route_packages.id"}


def test_route_package_blocked_urls_table_contract() -> None:
    table = Base.metadata.tables["route_package_blocked_urls"]
    assert set(table.columns.keys()) == {
        "id",
        "package_id",
        "trial_run_id",
        "url",
        "status",
        "blocked_reason",
        "released_at",
        "created_at",
    }
    assert table.columns["status"].type.enums == ["blocked_trial_quota", "released", "fallback"]
    assert "ix_rp_blocked_urls_package_status" in {idx.name for idx in table.indexes}
    fk_targets = {str(fk.target_fullname) for fk in table.columns["package_id"].foreign_keys}
    assert "domain_route_packages.id" in fk_targets
    trial_fk_targets = {str(fk.target_fullname) for fk in table.columns["trial_run_id"].foreign_keys}
    assert "route_package_trial_runs.id" in trial_fk_targets
