"""Whole-schema type, time, and identity contracts."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, Enum

from aichiver.db.enums import (
    ApexDomainStatus,
    GetUrlErrorKind,
    HumanJudgment,
    HumanSubjectKind,
    LlmOperation,
    LlmState,
    ProxyHealth,
    TopicPageLabel,
)
from aichiver.db.models import Base
from aichiver.db.models.base import (
    PROJECT_SECOND_NOW_SQL,
    ProjectSecond,
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
    SignedInt64,
)
from aichiver.db.sequence_policy import (
    CACHED_IDENTITY_COLUMNS,
    EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE,
    HIGH_THROUGHPUT_SEQUENCE_CACHE,
    SEQUENCE_CACHE_BY_COLUMN,
)
from tests.unit.db.schema_support import (
    EXPECTED_TABLES,
    postgresql_table_ddl,
)


EXPECTED_SIGNED_INTEGER_COLUMNS = {
    SignedInt16: {
        "crawl_plans.consecutive_failures",
        "get_captures.http_status",
        "get_url_states.last_http_status",
        "get_url_states.processing_consecutive_failures",
        "get_url_states.score",
        "get_url_states.topic_score",
        "get_url_states.uncertainty",
        "post_captures.http_status",
        "post_captures.proxy_endpoint_id",
        "proxy_endpoints.id",
        "proxy_endpoints.weight",
        "get_captures.proxy_endpoint_id",
        "apex_sessions.sticky_proxy_id",
        "sweep_state.id",
    },
    SignedInt32: {
        "apex_credentials.apex_domain_id",
        "apex_domains.id",
        "apex_domains.crawl_count",
        "apex_domains.failure_count",
        "apex_domains.pending_site_ai_package_id",
        "apex_domains.site_ai_package_id",
        "apex_domains.success_count",
        "apex_rate_limit_windows.used_cost",
        "apex_sessions.apex_domain_id",
        "artifact_files.id",
        "content_type_codes.id",
        "crawl_plans.apex_domain_id",
        "crawl_plans.id",
        "crawl_plans.interval_seconds",
        "crawl_plans.schedule_version",
        "crawl_plans.site_ai_package_id",
        "full_domains.apex_domain_id",
        "full_domains.id",
        "get_captures.content_type_code",
        "get_captures.url_id",
        "get_urls.full_domain_id",
        "get_urls.id",
        "get_url_states.score_version",
        "get_url_states.url_id",
        "human_labels.id",
        "llm_jobs.activation_expected_current_package_id",
        "llm_jobs.apex_domain_id",
        "llm_jobs.id",
        "llm_jobs.claim_epoch",
        "llm_jobs.target_package_id",
        "post_captures.content_type_code",
        "post_captures.url_id",
        "post_urls.full_domain_id",
        "post_urls.id",
        "post_urls.request_content_type_code",
        "site_ai_packages.id",
        "site_ai_frontend_registrations.package_id",
        "site_ai_frontend_release_manifests.package_id",
        "sweep_state.cursor",
        "topic_page_labels.id",
        "topic_page_labels.url_id",
        "topic_term_candidates.id",
        "url_blacklist_rules.id",
    },
    SignedInt64: {
        "apex_rate_limit_windows.duration_ns",
        "artifact_files.written_bytes",
        "artifacts.id",
        "get_captures.artifact_id",
        "get_captures.id",
        "get_url_states.last_complete_get_capture_id",
        "human_labels.subject_id",
        "post_captures.id",
        "post_captures.request_artifact_id",
        "post_captures.response_artifact_id",
        "proxy_endpoints.failure_count",
        "proxy_endpoints.success_count",
    },
}

EXPECTED_CODED_ENUM_COLUMNS = {
    "apex_domains.status": ApexDomainStatus,
    "get_url_states.last_fetch_error_kind": GetUrlErrorKind,
    "get_url_states.last_processing_error_kind": GetUrlErrorKind,
    "human_labels.judgment": HumanJudgment,
    "human_labels.subject_kind": HumanSubjectKind,
    "llm_jobs.operation": LlmOperation,
    "llm_jobs.state": LlmState,
    "proxy_endpoints.health": ProxyHealth,
    "topic_page_labels.label": TopicPageLabel,
}

EXPECTED_PROJECT_SECOND_COLUMNS = {
    False: {
        "apex_credentials.created_at",
        "apex_credentials.updated_at",
        "apex_domains.created_at",
        "apex_domains.updated_at",
        "apex_rate_limit_windows.window_started_at",
        "apex_sessions.cookies_updated_at",
        "apex_sessions.created_at",
        "apex_sessions.last_login_at",
        "apex_sessions.updated_at",
        "artifacts.created_at",
        "crawl_plans.created_at",
        "crawl_plans.last_run_at",
        "crawl_plans.updated_at",
        "get_url_states.last_fetch_attempted_at",
        "get_url_states.last_fetch_success_at",
        "get_url_states.last_processing_attempted_at",
        "get_url_states.last_processing_success_at",
        "human_labels.created_at",
        "llm_jobs.created_at",
        "llm_jobs.updated_at",
        "proxy_endpoints.created_at",
        "proxy_endpoints.last_failed_at",
        "proxy_endpoints.last_used_at",
        "proxy_endpoints.updated_at",
        "runtime_settings.created_at",
        "runtime_settings.updated_at",
        "site_ai_packages.created_at",
        "site_ai_packages.updated_at",
        "site_ai_frontend_registrations.created_at",
        "site_ai_frontend_registrations.updated_at",
        "sweep_state.sweep_started_at",
        "topic_page_labels.created_at",
        "topic_term_candidates.created_at",
        "url_blacklist_rules.created_at",
        "url_blacklist_rules.updated_at",
    },
    True: {
        "apex_rate_limit_windows.window_ends_at",
        "crawl_plans.next_run_at",
        "llm_jobs.claim_expires_at",
        "proxy_endpoints.cooldown_until",
        "site_ai_frontend_release_retentions.superseded_until",
    },
}

PROJECT_SECOND_DEFAULT_COLUMNS = {
    "apex_credentials.created_at",
    "apex_credentials.updated_at",
    "apex_domains.created_at",
    "apex_domains.updated_at",
    "apex_sessions.created_at",
    "apex_sessions.updated_at",
    "artifacts.created_at",
    "crawl_plans.created_at",
    "crawl_plans.updated_at",
    "human_labels.created_at",
    "llm_jobs.created_at",
    "llm_jobs.updated_at",
    "proxy_endpoints.created_at",
    "proxy_endpoints.updated_at",
    "runtime_settings.created_at",
    "runtime_settings.updated_at",
    "site_ai_packages.created_at",
    "site_ai_packages.updated_at",
    "site_ai_frontend_registrations.created_at",
    "site_ai_frontend_registrations.updated_at",
    "topic_page_labels.created_at",
    "topic_term_candidates.created_at",
    "url_blacklist_rules.created_at",
    "url_blacklist_rules.updated_at",
}

EXPECTED_POSTGRESQL_SERIAL_COLUMNS = {
    "SMALLSERIAL": {"proxy_endpoints.id"},
    "SERIAL": {
        "apex_domains.id",
        "artifact_files.id",
        "content_type_codes.id",
        "crawl_plans.id",
        "full_domains.id",
        "human_labels.id",
        "llm_jobs.id",
        "site_ai_packages.id",
        "topic_page_labels.id",
        "topic_term_candidates.id",
        "url_blacklist_rules.id",
    },
    "BIGSERIAL": set(),
}


def test_fresh_schema_contains_no_legacy_package_tables() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    assert {
        "crawler_scripts",
        "operation_runs",
        "script_trials",
        "site_ai_current_revisions",
        "site_ai_trial_runs",
        "site_ai_record_views",
        "url_leases",
    }.isdisjoint(Base.metadata.tables)


def test_integer_aliases_name_the_exact_signed_postgresql_widths() -> None:
    assert SignedInt16 is sa.SmallInteger
    assert SignedInt32 is sa.Integer
    assert SignedInt64 is sa.BigInteger


def test_every_persisted_time_point_uses_the_frozen_project_second_codec() -> None:
    actual = {False: set(), True: set()}
    defaults: set[str] = set()
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if isinstance(column.type, sa.DateTime):
                raise AssertionError(f"{table.name}.{column.name} stores a timestamp")
            if not isinstance(column.type, ProjectSecond):
                continue
            identity = f"{table.name}.{column.name}"
            actual[column.type.deadline].add(identity)
            if column.server_default is not None:
                assert str(column.server_default.arg) == PROJECT_SECOND_NOW_SQL
                defaults.add(identity)
            if identity not in {
                "artifacts.created_at",
                "get_url_states.last_fetch_attempted_at",
                "get_url_states.last_fetch_success_at",
                "get_url_states.last_processing_attempted_at",
                "get_url_states.last_processing_success_at",
            }:
                assert any(
                    isinstance(constraint, CheckConstraint)
                    and f"{column.name} >= 0" == str(constraint.sqltext)
                    for constraint in table.constraints
                ), identity

    assert actual == EXPECTED_PROJECT_SECOND_COLUMNS
    assert defaults == PROJECT_SECOND_DEFAULT_COLUMNS


def test_generic_soft_delete_columns_are_absent() -> None:
    assert all("is_deleted" not in table.c for table in Base.metadata.tables.values())


def test_every_integer_column_has_its_reviewed_signed_width() -> None:
    actual = {integer_type: set() for integer_type in EXPECTED_SIGNED_INTEGER_COLUMNS}

    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if not isinstance(column.type, sa.Integer):
                continue

            integer_type = type(column.type)
            assert integer_type in actual, (
                f"{table.name}.{column.name} uses unreviewed integer type "
                f"{integer_type.__name__}"
            )
            assert (
                not column.type._variant_mapping
            ), f"{table.name}.{column.name} retains a dialect-specific type variant"
            actual[integer_type].add(f"{table.name}.{column.name}")

    assert sum(map(len, actual.values())) == 69
    assert actual == EXPECTED_SIGNED_INTEGER_COLUMNS


def test_coded_enums_are_reviewed_signed_smallints_not_postgresql_enums() -> None:
    actual: dict[str, type] = {}

    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if isinstance(column.type, Enum):
                raise AssertionError(
                    f"{table.name}.{column.name} uses a PostgreSQL enum"
                )
            if isinstance(column.type, SignedInt16Enum):
                actual[f"{table.name}.{column.name}"] = column.type.enum_type
                assert type(column.type.impl) is SignedInt16

    assert actual == EXPECTED_CODED_ENUM_COLUMNS
    assert len(actual) + sum(map(len, EXPECTED_SIGNED_INTEGER_COLUMNS.values())) == 78


def test_integer_foreign_keys_have_the_same_width_as_their_targets() -> None:
    reviewed_types = set(EXPECTED_SIGNED_INTEGER_COLUMNS)

    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            source_type = type(foreign_key.parent.type)
            target_type = type(foreign_key.column.type)
            if source_type not in reviewed_types and target_type not in reviewed_types:
                continue

            relationship = (
                f"{foreign_key.parent.table.name}.{foreign_key.parent.name} -> "
                f"{foreign_key.column.table.name}.{foreign_key.column.name}"
            )
            assert source_type in reviewed_types, relationship
            assert target_type in reviewed_types, relationship
            assert source_type is target_type, relationship


def test_postgresql_uses_the_reviewed_serial_widths_only() -> None:
    serial_types = set(EXPECTED_POSTGRESQL_SERIAL_COLUMNS)
    actual: dict[str, str] = {}

    for table in Base.metadata.sorted_tables:
        for line in postgresql_table_ddl(table.name).splitlines():
            tokens = line.strip().rstrip(",").split()
            if len(tokens) >= 2 and tokens[1] in serial_types:
                column_name = tokens[0].strip('"')
                actual[f"{table.name}.{column_name}"] = tokens[1]

    expected = {
        column_name: serial_type
        for serial_type, column_names in EXPECTED_POSTGRESQL_SERIAL_COLUMNS.items()
        for column_name in column_names
    }
    assert actual == expected


def test_only_high_throughput_ids_use_cached_postgresql_identity() -> None:
    actual: dict[str, int | None] = {}
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if column.identity is not None:
                actual[f"{table.name}.{column.name}"] = column.identity.cache

    assert (
        set(actual)
        == CACHED_IDENTITY_COLUMNS
        == {
            "get_urls.id",
            "post_urls.id",
        }
    )
    assert set(actual.values()) == {HIGH_THROUGHPUT_SEQUENCE_CACHE} == {1024}
    assert SEQUENCE_CACHE_BY_COLUMN["proxy_endpoints.id"] == 1
    assert {
        "artifacts.id",
        "get_captures.id",
        "get_url_states.url_id",
        "post_captures.id",
    }.issubset(EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE)

    for identity in sorted(CACHED_IDENTITY_COLUMNS):
        table_name, column_name = identity.split(".")
        ddl = postgresql_table_ddl(table_name)
        assert (
            f"{column_name} " in ddl
            and "GENERATED BY DEFAULT AS IDENTITY (CACHE 1024)" in ddl
        )
