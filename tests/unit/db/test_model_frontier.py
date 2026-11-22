"""Frontier identity, scheduling, and settlement model contracts."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from aichiver.db.models import Base
from aichiver.db.models.base import SignedInt16, SignedInt32, SignedInt64
from tests.unit.db.schema_support import foreign_keys, index_columns, unique_columns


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
        "consecutive_failures",
        "enabled",
        "task_name",
        "last_error",
    ]
    assert {"entrypoint", "status", "route_script_id"}.isdisjoint(table.c)
    assert foreign_keys("crawl_plans") == {
        "site_ai_package_id": ("site_ai_packages.id", "CASCADE"),
        "apex_domain_id": ("apex_domains.id", None),
    }
    assert table.c.site_ai_package_id.nullable is False
    assert table.c.apex_domain_id.nullable is True
    assert table.c.interval_seconds.nullable is False
    assert str(table.c.schedule_version.server_default.arg) == "0"
    assert str(table.c.enabled.server_default.arg).lower() == "true"
    # Plan identity is (package, task, apex), serialized by the package's call FIFO.
    assert unique_columns("crawl_plans") == set()
    assert index_columns("crawl_plans") == {("site_ai_package_id",)}


def test_get_url_state_separates_processing_fetch_capture_and_score_facts() -> None:
    identity = Base.metadata.tables["get_urls"]
    state = Base.metadata.tables["get_url_states"]
    assert list(state.c.keys()) == [
        "learning_capture_id",
        "last_processing_attempted_at",
        "last_fetch_attempted_at",
        "last_fetch_success_at",
        "url_id",
        "score_version",
        "processing_completed_count",
        "score",
        "epistemic",
        "page_pct",
        "best_parent_pct",
        "frontier_rank",
        "admission_propensity",
        "processing_consecutive_failures",
        "last_http_status",
        "last_processing_error_kind",
        "last_fetch_error_kind",
        "discovered_kind", "response_kind",
        "admitted", "suppression_reason",
    ]
    assert not identity.foreign_keys
    assert not state.foreign_keys
    assert state.c.url_id.autoincrement is False
    assert state.c.url_id.identity is None
    assert state.c.url_id.server_default is None
    assert str(state.c.score_version.server_default.arg) == "0"
    assert type(state.c.score_version.type) is SignedInt32
    for name in ("epistemic", "page_pct", "best_parent_pct"):
        assert state.c[name].nullable is True
        assert state.c[name].server_default is None
        assert type(state.c[name].type) is SignedInt16
    assert str(state.c.processing_completed_count.server_default.arg) == "0"
    assert type(state.c.processing_completed_count.type) is SignedInt32


def test_current_page_labels_use_the_url_identity_without_a_second_key() -> None:
    table = Base.metadata.tables["topic_page_labels"]
    assert list(table.primary_key.columns.keys()) == ["url_id"]
    assert "id" not in table.c
    assert table.c.url_id.identity is None
    assert table.c.url_id.autoincrement is False
    assert unique_columns("topic_page_labels") == set()
    assert not table.indexes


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
        "urgency_policy_state",
    ]
    assert {column.name for column in table.primary_key.columns} == {"id"}
    assert table.c.id.autoincrement is False
    assert table.c.sweep_started_at.nullable is False
    assert table.c.fixed_tail.nullable is False
    assert table.c.threshold_round.nullable is False
    assert table.c.urgency_policy_state.nullable is False
    assert isinstance(table.c.urgency_policy_state.type, sa.Text)
    assert not table.foreign_keys
    assert not table.indexes
    assert type(table.c.cursor.type) is SignedInt64
    assert type(table.c.fixed_tail.type) is SignedInt64
    assert type(table.c.threshold_round.type) is SignedInt32
