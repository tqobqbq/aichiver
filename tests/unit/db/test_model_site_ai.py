"""Site-AI package, domain, frontend, and network-state model contracts."""

from __future__ import annotations

from sqlalchemy import CheckConstraint

from aichiver.db.models import Base
from aichiver.db.models.base import ProjectSecond, SignedInt16
from tests.unit.db.schema_support import (
    foreign_keys,
    fresh_migration_metadata,
    index_columns,
    unique_columns,
)


def test_package_and_apex_models_are_minimal_routing_state() -> None:
    package = Base.metadata.tables["site_ai_packages"]
    assert set(package.c.keys()) == {
        "id",
        "is_active",
        "current_commit_oid",
        "frontend_registered_name",
        "frontend_static_root",
    }
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in package.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert set(checks) == {
        "ck_site_ai_packages_current_commit",
        "ck_site_ai_packages_frontend_shape",
    }
    assert (
        checks["ck_site_ai_packages_frontend_shape"]
        == "(frontend_registered_name IS NULL) = (frontend_static_root IS NULL)"
    )
    assert index_columns("site_ai_packages") == {("frontend_registered_name",)}

    apex = Base.metadata.tables["apex_domains"]
    assert set(apex.c.keys()) == {
        "id",
        "site_ai_package_id",
        "pending_site_ai_package_id",
        "status",
        "site_ai_package_waiting",
        "apex_hostname",
    }
    assert foreign_keys("apex_domains") == {
        "site_ai_package_id": ("site_ai_packages.id", "RESTRICT"),
        "pending_site_ai_package_id": ("site_ai_packages.id", "RESTRICT"),
    }
    indexed_columns = index_columns("apex_domains")
    assert ("site_ai_package_id",) in indexed_columns
    assert ("pending_site_ai_package_id",) in indexed_columns
    assert ("apex_hostname",) not in indexed_columns


def test_apex_blacklist_is_only_persistent_apex_identity() -> None:
    table = Base.metadata.tables["apex_blacklist"]
    assert list(table.c.keys()) == ["apex_domain_id"]
    assert {column.name for column in table.primary_key.columns} == {"apex_domain_id"}
    assert foreign_keys("apex_blacklist") == {
        "apex_domain_id": ("apex_domains.id", "CASCADE")
    }
    assert not table.indexes
    assert unique_columns("apex_blacklist") == set()
    assert not [
        constraint
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    ]


def test_frontend_release_identity_is_package_cascaded_with_inline_retention() -> None:
    manifest = Base.metadata.tables["site_ai_frontend_release_manifests"]
    assert list(manifest.c.keys()) == [
        "package_id",
        "package_revision",
        "source_revision",
        "registered_name",
        "static_root",
        "superseded_until",
    ]
    assert {column.name for column in manifest.primary_key.columns} == {
        "package_revision"
    }
    assert foreign_keys("site_ai_frontend_release_manifests") == {
        "package_id": ("site_ai_packages.id", "CASCADE")
    }
    assert index_columns("site_ai_frontend_release_manifests") == {("package_id",)}
    assert isinstance(manifest.c.superseded_until.type, ProjectSecond)
    assert manifest.c.superseded_until.type.deadline is True
    shape = next(
        constraint
        for constraint in manifest.constraints
        if isinstance(constraint, CheckConstraint)
    )
    assert shape.name == "ck_site_ai_frontend_release_manifest_shape"


def test_removed_proxy_session_and_frontend_one_to_one_tables_are_absent() -> None:
    removed = {
        "proxy_endpoints",
        "apex_sessions",
        "site_ai_frontend_registrations",
        "site_ai_frontend_release_retentions",
    }
    assert removed.isdisjoint(Base.metadata.tables)
    assert removed.isdisjoint(fresh_migration_metadata().tables)


def test_content_type_codebook_and_apex_rate_limits_are_compact() -> None:
    content_types = Base.metadata.tables["content_type_codes"]
    assert set(content_types.c.keys()) == {"id", "name"}
    assert type(content_types.c.id.type) is SignedInt16
    assert unique_columns("content_type_codes") == {("name",)}
    assert not content_types.indexes

    rate_limits = Base.metadata.tables["apex_rate_limit_windows"]
    assert list(rate_limits.c.keys()) == [
        "duration_seconds",
        "window_ends_at",
        "used_cost",
        "apex_hostname",
    ]
    assert {column.name for column in rate_limits.primary_key.columns} == {
        "apex_hostname",
        "duration_seconds",
    }
    assert isinstance(rate_limits.c.window_ends_at.type, ProjectSecond)
    assert rate_limits.c.window_ends_at.type.deadline is True
    assert not [
        constraint
        for constraint in rate_limits.constraints
        if isinstance(constraint, CheckConstraint)
    ]
    assert not rate_limits.indexes
