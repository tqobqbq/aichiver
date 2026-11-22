"""Site-AI package, domain, frontend, and network-state model contracts."""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import ARRAY

from aichiver.db.models import Base
from aichiver.db.models.base import ProjectSecond, SignedInt16, SignedInt32
from tests.unit.db.schema_support import (
    foreign_keys,
    index_columns,
    unique_columns,
)


def test_package_and_apex_models_are_minimal_routing_state() -> None:
    package = Base.metadata.tables["site_ai_packages"]
    assert set(package.c.keys()) == {
        "id",
        "runtime_paused",
        "current_commit_oid",
        "frontend_registered_name",
    }
    assert index_columns("site_ai_packages") == {("frontend_registered_name",)}

    apex = Base.metadata.tables["apex_domains"]
    assert set(apex.c.keys()) == {
        "id",
        "site_ai_package_id",
        "status",
        "apex_hostname",
        "success_count",
        "failure_count",
        "automatic_authoring_count",
    }
    assert foreign_keys("apex_domains") == {}
    indexed_columns = index_columns("apex_domains")
    assert ("site_ai_package_id",) in indexed_columns
    assert ("apex_hostname",) not in indexed_columns


def test_apex_blacklist_is_only_persistent_apex_identity() -> None:
    table = Base.metadata.tables["apex_blacklist"]
    assert list(table.c.keys()) == ["apex_domain_id"]
    assert {column.name for column in table.primary_key.columns} == {"apex_domain_id"}
    assert foreign_keys("apex_blacklist") == {
        "apex_domain_id": ("apex_domains.id", None)
    }
    assert not table.indexes
    assert unique_columns("apex_blacklist") == set()


def test_frontend_release_manifest_table_is_absent() -> None:
    assert "site_ai_frontend_release_manifests" not in Base.metadata.tables


def test_removed_proxy_session_and_frontend_one_to_one_tables_are_absent() -> None:
    removed = {
        "proxy_endpoints",
        "apex_sessions",
        "site_ai_frontend_registrations",
        "site_ai_frontend_release_retentions",
    }
    assert removed.isdisjoint(Base.metadata.tables)


def test_content_type_codebook_and_apex_rate_limits_are_compact() -> None:
    content_types = Base.metadata.tables["content_type_codes"]
    assert set(content_types.c.keys()) == {"id", "name"}
    assert type(content_types.c.id.type) is SignedInt16
    assert unique_columns("content_type_codes") == {("name",)}
    assert not content_types.indexes

    rate_limits = Base.metadata.tables["apex_rate_limit_windows"]
    assert list(rate_limits.c.keys()) == [
        "apex_domain_id",
        "duration_seconds",
        "window_ends_at",
        "used_cost",
    ]
    assert {column.name for column in rate_limits.primary_key.columns} == {
        "apex_domain_id",
        "duration_seconds",
    }
    assert isinstance(rate_limits.c.window_ends_at.type, ProjectSecond)
    assert rate_limits.c.window_ends_at.type.deadline is True
    assert not rate_limits.indexes
    for name in ("apex_rate_limit_policies", "apex_rate_limit_windows"):
        table = Base.metadata.tables[name]
        assert "apex_hostname" not in table.c
        assert foreign_keys(name) == {"apex_domain_id": ("apex_domains.id", None)}


def test_site_accounts_use_apex_identity_and_small_integer_account_slots() -> None:
    table = Base.metadata.tables["site_accounts"]
    assert list(table.primary_key.columns.keys()) == ["apex_domain_id", "account_id"]
    assert set(table.c.keys()) == {"apex_domain_id", "account_id", "username", "password", "cookies"}
    assert type(table.c.account_id.type) is SignedInt16
    assert table.c.account_id.identity is None
    assert foreign_keys("site_accounts") == {"apex_domain_id": ("apex_domains.id", None)}


def test_authoring_thresholds_are_native_integer_arrays() -> None:
    thresholds = Base.metadata.tables["site_ai_authoring_policy"].c.thresholds
    assert isinstance(thresholds.type, ARRAY)
    assert type(thresholds.type.item_type) is SignedInt32


def test_runtime_failure_events_only_store_default_package_failures() -> None:
    table = Base.metadata.tables["runtime_failure_events"]
    assert "package_id" not in table.c
    assert index_columns("runtime_failure_events") == {
        ("occurred_at", "id"), ("diagnosis_job_id",),
    }
