"""Frontier identity, scheduling, and settlement model contracts."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.dialects import postgresql

from aichiver.db.models import Base
from aichiver.db.models.base import SignedInt16, SignedInt32
from tests.unit.db.schema_support import foreign_keys, unique_columns


def test_crawl_plan_identity_is_package_owned_with_optional_apex_context() -> None:
    table = Base.metadata.tables["crawl_plans"]
    assert list(table.c.keys()) == [
        "next_run_at",
        "last_run_at",
        "id",
        "site_ai_package_id",
        "apex_domain_id",
        "interval_seconds",
        "schedule_version",
        "last_settlement_token",
        "consecutive_failures",
        "enabled",
        "task_name",
        "last_error",
    ]
    assert {"entrypoint", "status", "route_script_id"}.isdisjoint(table.c)
    assert foreign_keys("crawl_plans") == {
        "site_ai_package_id": ("site_ai_packages.id", "CASCADE"),
        "apex_domain_id": ("apex_domains.id", "CASCADE"),
    }
    assert table.c.site_ai_package_id.nullable is False
    assert table.c.apex_domain_id.nullable is True
    assert table.c.interval_seconds.nullable is False
    assert str(table.c.schedule_version.server_default.arg) == "0"
    assert table.c.last_settlement_token.server_default is None
    assert str(table.c.enabled.server_default.arg).lower() == "true"
    unique = next(
        constraint
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    )
    assert tuple(column.name for column in unique.columns) == (
        "site_ai_package_id",
        "apex_domain_id",
        "task_name",
    )
    assert unique.dialect_options["postgresql"]["nulls_not_distinct"] is True
    assert {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_crawl_plans_interval_positive",
        "ck_crawl_plans_schedule_version_non_negative",
        "ck_crawl_plans_failures_non_negative",
    }
    assert not table.indexes


def test_get_url_state_separates_processing_fetch_capture_and_score_facts() -> None:
    identity = Base.metadata.tables["get_urls"]
    state = Base.metadata.tables["get_url_states"]
    assert list(state.c.keys()) == [
        "last_processing_attempted_at",
        "last_processing_success_at",
        "last_fetch_attempted_at",
        "last_fetch_success_at",
        "url_id",
        "score_version",
        "score",
        "topic_score",
        "one_hop_score",
        "uncertainty",
        "processing_completed_count",
        "processing_consecutive_failures",
        "last_http_status",
        "last_processing_error_kind",
        "last_fetch_error_kind",
        "suppression_reason",
    ]
    assert not {
        constraint
        for constraint in identity.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert not [
        constraint
        for constraint in state.constraints
        if isinstance(constraint, CheckConstraint)
    ]
    assert not identity.foreign_keys
    assert not state.foreign_keys
    assert state.c.url_id.autoincrement is False
    assert state.c.url_id.identity is None
    assert state.c.url_id.server_default is None
    assert str(state.c.score_version.server_default.arg) == "0"
    assert type(state.c.score_version.type) is SignedInt32
    assert state.c.one_hop_score.nullable is True
    assert state.c.one_hop_score.server_default is None
    assert type(state.c.one_hop_score.type) is SignedInt16
    assert str(state.c.processing_completed_count.server_default.arg) == "0"
    assert type(state.c.processing_completed_count.type) is SignedInt32


def test_url_identity_uses_https_flag_and_persisted_xxh3_digest() -> None:
    get_urls = Base.metadata.tables["get_urls"]
    post_urls = Base.metadata.tables["post_urls"]

    assert unique_columns("get_urls") == {
        ("full_domain_id", "is_https", "path_digest")
    }
    assert unique_columns("post_urls") == {
        (
            "full_domain_id",
            "is_https",
            "path_digest",
            "request_content_type_code",
        )
    }
    assert not get_urls.indexes
    assert not post_urls.indexes
    for table in (get_urls, post_urls):
        assert not table.foreign_keys
        assert "scheme_code" not in table.c
        assert isinstance(table.c.path_digest.type, postgresql.UUID)
        assert table.c.path_digest.type.as_uuid is True
        assert isinstance(table.c.is_https.type, sa.Boolean)
        assert {"original_url", "is_deleted"}.isdisjoint(table.c)


def test_sweep_state_is_one_complete_durable_round_snapshot() -> None:
    assert "sweep_completions" not in Base.metadata.tables
    table = Base.metadata.tables["sweep_state"]

    assert list(table.c.keys()) == [
        "id",
        "cursor",
        "sweep_started_at",
        "fixed_tail",
        "threshold_round",
        "urgency_policy_version",
    ]
    assert {column.name for column in table.primary_key.columns} == {"id"}
    assert table.c.id.autoincrement is False
    assert table.c.sweep_started_at.nullable is False
    assert table.c.fixed_tail.nullable is False
    assert table.c.threshold_round.nullable is False
    assert table.c.urgency_policy_version.nullable is False
    assert table.c.urgency_policy_version.type.length == 64
    assert not table.foreign_keys
    assert not table.indexes
    assert {
        constraint.name
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_sweep_state_singleton",
        "ck_sweep_state_cursor_non_negative",
        "ck_sweep_state_started_project_second",
        "ck_sweep_state_fixed_tail_non_negative",
        "ck_sweep_state_cursor_within_fixed_tail",
        "ck_sweep_state_threshold_range",
        "ck_sweep_state_policy_version_length",
    }
    cursor_constraint = next(
        constraint
        for constraint in table.constraints
        if constraint.name == "ck_sweep_state_cursor_non_negative"
    )
    assert str(cursor_constraint.sqltext) == "cursor >= 0"
    assert type(table.c.fixed_tail.type) is SignedInt32
    assert type(table.c.threshold_round.type) is SignedInt32
