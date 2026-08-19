"""Site-AI package, domain, frontend, and network-state model contracts."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import CheckConstraint

from aichiver.db.models import Base
from aichiver.db.models.base import ProjectSecond, SignedInt16
from tests.unit.db.schema_support import (
    foreign_keys,
    index_columns,
    unique_columns,
)


def test_package_and_apex_models_are_the_minimal_routing_state() -> None:
    package = Base.metadata.tables["site_ai_packages"]
    assert set(package.c.keys()) == {"id", "is_active", "created_at", "updated_at"}
    assert package.c.is_active.nullable is False
    assert str(package.c.is_active.server_default.arg).lower() == "false"
    assert {
        constraint.name
        for constraint in package.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_site_ai_packages_created_at_project_second",
        "ck_site_ai_packages_updated_at_project_second",
    }
    assert not package.indexes

    apex = Base.metadata.tables["apex_domains"]
    assert {
        "site_ai_package_id",
        "pending_site_ai_package_id",
        "site_ai_package_waiting",
    }.issubset(apex.c.keys())
    assert {"route_script_id", "site_ai_generation_attempt_count"}.isdisjoint(
        apex.c.keys()
    )
    assert apex.c.site_ai_package_id.nullable is False
    assert str(apex.c.site_ai_package_id.server_default.arg) == "0"
    assert apex.c.pending_site_ai_package_id.nullable is True
    assert apex.c.site_ai_package_waiting.nullable is False
    assert str(apex.c.site_ai_package_waiting.server_default.arg).lower() == "false"
    assert foreign_keys("apex_domains") == {
        "site_ai_package_id": ("site_ai_packages.id", "RESTRICT"),
        "pending_site_ai_package_id": ("site_ai_packages.id", "RESTRICT"),
    }
    indexed_columns = index_columns("apex_domains")
    assert ("site_ai_package_id",) in indexed_columns
    assert ("pending_site_ai_package_id",) in indexed_columns
    assert ("apex_hostname",) not in indexed_columns
    pending_index = next(
        index
        for index in apex.indexes
        if index.name == "ix_apex_domains_pending_site_ai_package_id"
    )
    assert str(pending_index.dialect_options["postgresql"]["where"]) == (
        "pending_site_ai_package_id IS NOT NULL"
    )


def test_url_blacklist_rules_are_persistent_project_state() -> None:
    table = Base.metadata.tables["url_blacklist_rules"]
    assert list(table.c.keys()) == [
        "created_at",
        "updated_at",
        "id",
        "enabled",
        "kind",
        "pattern",
    ]
    assert str(table.c.enabled.server_default.arg).lower() == "true"
    assert table.c.kind.type.length == 32
    assert isinstance(table.c.pattern.type, sa.Text)
    assert not table.foreign_keys
    assert not table.indexes
    assert unique_columns("url_blacklist_rules") == set()
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert checks == {
        "ck_url_blacklist_rules_kind": (
            "kind::text = ANY (ARRAY["
            "'exact'::text, "
            "'host'::text, "
            "'path_prefix'::text, "
            "'glob'::text"
            "])"
        ),
        "ck_url_blacklist_rules_created_at_project_second": "created_at >= 0",
        "ck_url_blacklist_rules_updated_at_project_second": "updated_at >= 0",
    }


def test_frontend_release_identity_is_immutable_and_package_cascaded() -> None:
    registration = Base.metadata.tables["site_ai_frontend_registrations"]
    assert list(registration.c.keys()) == [
        "created_at",
        "updated_at",
        "package_id",
        "registered_name",
        "static_root",
    ]
    assert {column.name for column in registration.primary_key.columns} == {
        "package_id"
    }
    assert registration.c.package_id.autoincrement is False
    assert foreign_keys("site_ai_frontend_registrations") == {
        "package_id": ("site_ai_packages.id", "CASCADE")
    }
    assert unique_columns("site_ai_frontend_registrations") == {
        ("registered_name",)
    }

    manifest = Base.metadata.tables["site_ai_frontend_release_manifests"]
    assert list(manifest.c.keys()) == [
        "package_id",
        "package_revision",
        "source_commit_oid",
        "source_digest",
        "registered_name",
        "static_root",
        "materialized_digest",
    ]
    assert {column.name for column in manifest.primary_key.columns} == {
        "package_revision"
    }
    assert foreign_keys("site_ai_frontend_release_manifests") == {
        "package_id": ("site_ai_packages.id", "CASCADE")
    }
    assert index_columns("site_ai_frontend_release_manifests") == {("package_id",)}
    shape = next(
        constraint
        for constraint in manifest.constraints
        if isinstance(constraint, CheckConstraint)
    )
    assert shape.name == "ck_site_ai_frontend_release_manifest_shape"
    assert "registered_name IS NULL" in str(shape.sqltext)
    assert "materialized_digest IS NOT NULL" in str(shape.sqltext)

    retention = Base.metadata.tables["site_ai_frontend_release_retentions"]
    assert list(retention.c.keys()) == ["superseded_until", "package_revision"]
    assert {column.name for column in retention.primary_key.columns} == {
        "package_revision"
    }
    assert foreign_keys("site_ai_frontend_release_retentions") == {
        "package_revision": (
            "site_ai_frontend_release_manifests.package_revision",
            "CASCADE",
        )
    }
    assert isinstance(retention.c.superseded_until.type, ProjectSecond)
    assert retention.c.superseded_until.type.deadline is True


def test_credentials_are_one_mutable_hard_deleted_row_per_apex() -> None:
    credentials = Base.metadata.tables["apex_credentials"]
    assert "id" not in credentials.c
    assert {column.name for column in credentials.primary_key.columns} == {
        "apex_domain_id"
    }
    assert {"deleted_at", "is_deleted"}.isdisjoint(credentials.c.keys())
    assert unique_columns("apex_credentials") == set()
    assert index_columns("apex_credentials") == set()

    session = Base.metadata.tables["apex_sessions"]
    assert "id" not in session.c
    assert {column.name for column in session.primary_key.columns} == {
        "apex_domain_id"
    }
    assert unique_columns("apex_sessions") == set()
    assert not session.indexes


def test_proxy_identity_uses_signed_smallint_without_redundant_id_check() -> None:
    references = {
        "proxy_endpoints.id",
        "apex_sessions.sticky_proxy_id",
        "get_captures.proxy_endpoint_id",
        "post_captures.proxy_endpoint_id",
    }
    for identity in references:
        table_name, column_name = identity.split(".")
        assert type(Base.metadata.tables[table_name].c[column_name].type) is SignedInt16
    proxy = Base.metadata.tables["proxy_endpoints"]
    assert not any(
        constraint.name == "ck_proxy_endpoints_id_range"
        for constraint in proxy.constraints
        if isinstance(constraint, CheckConstraint)
    )


def test_content_type_codebook_and_global_apex_rate_limits_remain_core_schema() -> None:
    content_types = Base.metadata.tables["content_type_codes"]
    assert set(content_types.c.keys()) == {"id", "name"}
    assert unique_columns("content_type_codes") == {("name",)}
    assert not content_types.indexes

    rate_limits = Base.metadata.tables["apex_rate_limit_windows"]
    assert {column.name for column in rate_limits.primary_key.columns} == {
        "apex_hostname",
        "duration_ns",
    }
    assert {
        constraint.name
        for constraint in rate_limits.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_apex_rate_limit_duration_positive",
        "ck_apex_rate_limit_window_order",
        "ck_apex_rate_limit_window_started_project_second",
        "ck_apex_rate_limit_window_ends_project_second",
    }
    assert not rate_limits.indexes
