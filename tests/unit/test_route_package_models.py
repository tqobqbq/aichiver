"""Tests for DomainRoutePackage model schema contract."""

from webarchiver.db.models import Base


def test_domain_route_package_table_exists() -> None:
    table = Base.metadata.tables["domain_route_packages"]
    assert table is not None

    # Exact column set
    actual_columns = set(table.columns.keys())
    expected_columns = {
        "id",
        "apex_domain_id",
        "folder_id",
        "status",
        "version",
        "reviewed_at",
        "review_note",
        "enabled_at",
        "disabled_at",
        "created_at",
    }
    assert actual_columns == expected_columns, f"Missing: {expected_columns - actual_columns}, Extra: {actual_columns - expected_columns}"

    # Composite index on (apex_domain_id, status)
    index_names = {idx.name for idx in table.indexes}
    assert "ix_dr_packages_domain_status" in index_names, f"Got indexes: {index_names}"

    # Foreign key to apex_domains
    fk_targets = {str(fk.target_fullname) for fk in table.columns["apex_domain_id"].foreign_keys}
    assert "apex_domains.id" in fk_targets
