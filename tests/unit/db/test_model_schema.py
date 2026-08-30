"""Whole-schema type, time, and identity contracts."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import Enum

from aichiver.db.enums import (
    ApexDomainStatus,
    GetUrlErrorKind,
    LlmOperation,
    LlmState,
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
from tests.unit.db.schema_support import EXPECTED_TABLES, postgresql_table_ddl



def test_final_schema_object_counts_are_frozen() -> None:
    tables = tuple(Base.metadata.tables.values())
    assert {
        "tables": len(tables),
        "foreign_keys": sum(
            isinstance(constraint, sa.ForeignKeyConstraint)
            for table in tables
            for constraint in table.constraints
        ),
        "checks": sum(
            isinstance(constraint, sa.CheckConstraint)
            for table in tables
            for constraint in table.constraints
        ),
        "table_uniques": sum(
            isinstance(constraint, sa.UniqueConstraint)
            for table in tables
            for constraint in table.constraints
        ),
        "explicit_indexes": sum(len(table.indexes) for table in tables),
    } == {
        "tables": 20,
        "foreign_keys": 10,
        "checks": 25,
        "table_uniques": 8,
        "explicit_indexes": 13,
    }


EXPECTED_SIGNED_INTEGER_COLUMNS = {
    SignedInt16: {
        "content_type_codes.id",
        "crawl_plans.consecutive_failures",
        "get_captures.content_type_code",
        "get_captures.http_status",
        "get_url_states.last_http_status",
        "get_url_states.one_hop_score",
        "get_url_states.processing_consecutive_failures",
        "get_url_states.score",
        "get_url_states.topic_score",
        "get_url_states.uncertainty",
        "post_captures.content_type_code",
        "post_captures.http_status",
        "post_urls.request_content_type_code",
        "sweep_state.id",
        "topic_keyword_matcher_state.id",
        "topic_page_labels.source_code",
    },
    SignedInt32: {
        "apex_blacklist.apex_domain_id",
        "apex_domains.id",
        "apex_domains.pending_site_ai_package_id",
        "apex_domains.site_ai_package_id",
        "apex_rate_limit_windows.duration_seconds",
        "apex_rate_limit_windows.used_cost",
        "artifact_files.id",
        "crawl_plans.apex_domain_id",
        "crawl_plans.id",
        "crawl_plans.interval_seconds",
        "crawl_plans.schedule_version",
        "crawl_plans.site_ai_package_id",
        "full_domains.apex_domain_id",
        "full_domains.id",
        "get_captures.url_id",
        "get_url_states.processing_completed_count",
        "get_url_states.score_version",
        "get_url_states.url_id",
        "get_urls.full_domain_id",
        "get_urls.id",
        "llm_jobs.activation_expected_current_package_id",
        "llm_jobs.apex_domain_id",
        "llm_jobs.claim_epoch",
        "llm_jobs.id",
        "llm_jobs.target_package_id",
        "post_captures.url_id",
        "post_urls.full_domain_id",
        "post_urls.id",
        "site_ai_frontend_release_manifests.package_id",
        "site_ai_packages.id",
        "sweep_state.cursor",
        "sweep_state.fixed_tail",
        "sweep_state.threshold_round",
        "topic_page_labels.id",
        "topic_page_labels.url_id",
        "topic_term_candidates.id",
    },
    SignedInt64: {
        "artifact_files.written_bytes",
        "artifacts.id",
        "get_captures.artifact_id",
        "get_captures.id",
        "post_captures.id",
        "post_captures.request_artifact_id",
        "post_captures.response_artifact_id",
        "topic_keyword_matcher_state.generation",
    },
}

EXPECTED_CODED_ENUM_COLUMNS = {
    "apex_domains.status": ApexDomainStatus,
    "get_url_states.last_fetch_error_kind": GetUrlErrorKind,
    "get_url_states.last_processing_error_kind": GetUrlErrorKind,
    "llm_jobs.operation": LlmOperation,
    "llm_jobs.state": LlmState,
    "topic_page_labels.label": TopicPageLabel,
}

EXPECTED_PROJECT_SECOND_COLUMNS = {
    False: {
        "crawl_plans.last_run_at",
        "get_url_states.last_fetch_attempted_at",
        "get_url_states.last_fetch_success_at",
        "get_url_states.last_processing_attempted_at",
        "get_url_states.last_processing_success_at",
        "sweep_state.sweep_started_at",
        "topic_page_labels.created_at",
    },
    True: {
        "apex_rate_limit_windows.window_ends_at",
        "crawl_plans.next_run_at",
        "llm_jobs.claim_expires_at",
        "site_ai_frontend_release_manifests.superseded_until",
    },
}

EXPECTED_POSTGRESQL_SERIAL_COLUMNS = {
    "SMALLSERIAL": {"content_type_codes.id"},
    "SERIAL": {
        "apex_domains.id",
        "artifact_files.id",
        "crawl_plans.id",
        "full_domains.id",
        "llm_jobs.id",
        "site_ai_packages.id",
        "topic_page_labels.id",
        "topic_term_candidates.id",
    },
    "BIGSERIAL": set(),
}


def test_fresh_schema_contains_only_the_final_table_set() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    assert {
        "apex_sessions",
        "proxy_endpoints",
        "site_ai_frontend_registrations",
        "site_ai_frontend_release_retentions",
        "url_blacklist_rules",
    }.isdisjoint(Base.metadata.tables)


def test_integer_aliases_name_the_exact_signed_postgresql_widths() -> None:
    assert SignedInt16 is sa.SmallInteger
    assert SignedInt32 is sa.Integer
    assert SignedInt64 is sa.BigInteger


def test_every_persisted_time_point_uses_project_second() -> None:
    actual = {False: set(), True: set()}
    defaults: set[str] = set()
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            assert not isinstance(column.type, sa.DateTime), (
                f"{table.name}.{column.name} stores a timestamp"
            )
            if isinstance(column.type, ProjectSecond):
                identity = f"{table.name}.{column.name}"
                actual[column.type.deadline].add(identity)
                if column.server_default is not None:
                    assert str(column.server_default.arg) == PROJECT_SECOND_NOW_SQL
                    defaults.add(identity)

    assert actual == EXPECTED_PROJECT_SECOND_COLUMNS
    assert defaults == {"topic_page_labels.created_at"}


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
            assert not column.type._variant_mapping
            actual[integer_type].add(f"{table.name}.{column.name}")

    assert actual == EXPECTED_SIGNED_INTEGER_COLUMNS


def test_coded_enums_are_reviewed_signed_smallints_not_postgresql_enums() -> None:
    actual: dict[str, type] = {}
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if isinstance(column.type, Enum):
                raise AssertionError(f"{table.name}.{column.name} uses a PostgreSQL enum")
            if isinstance(column.type, SignedInt16Enum):
                actual[f"{table.name}.{column.name}"] = column.type.enum_type
                assert type(column.type.impl) is SignedInt16
    assert actual == EXPECTED_CODED_ENUM_COLUMNS


def test_integer_foreign_keys_have_the_same_width_as_their_targets() -> None:
    reviewed_types = set(EXPECTED_SIGNED_INTEGER_COLUMNS)
    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            source_type = type(foreign_key.parent.type)
            target_type = type(foreign_key.column.type)
            if source_type not in reviewed_types and target_type not in reviewed_types:
                continue
            assert source_type is target_type, (
                f"{foreign_key.parent.table.name}.{foreign_key.parent.name} -> "
                f"{foreign_key.column.table.name}.{foreign_key.column.name}"
            )


def test_postgresql_uses_only_the_reviewed_serial_widths() -> None:
    actual: dict[str, str] = {}
    for table in Base.metadata.sorted_tables:
        for line in postgresql_table_ddl(table.name).splitlines():
            tokens = line.strip().rstrip(",").split()
            if len(tokens) >= 2 and tokens[1] in EXPECTED_POSTGRESQL_SERIAL_COLUMNS:
                actual[f"{table.name}.{tokens[0].strip(chr(34))}"] = tokens[1]
    expected = {
        column: serial
        for serial, columns in EXPECTED_POSTGRESQL_SERIAL_COLUMNS.items()
        for column in columns
    }
    assert actual == expected


def test_only_get_and_post_url_ids_use_cached_postgresql_identity() -> None:
    actual: dict[str, int | None] = {}
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if column.identity is not None:
                actual[f"{table.name}.{column.name}"] = column.identity.cache

    assert set(actual) == CACHED_IDENTITY_COLUMNS == {"get_urls.id", "post_urls.id"}
    assert set(actual.values()) == {HIGH_THROUGHPUT_SEQUENCE_CACHE} == {1024}
    assert set(SEQUENCE_CACHE_BY_COLUMN) == {
        "apex_domains.id",
        "artifact_files.id",
        "content_type_codes.id",
        "crawl_plans.id",
        "full_domains.id",
        "get_urls.id",
        "llm_jobs.id",
        "post_urls.id",
        "site_ai_packages.id",
        "topic_page_labels.id",
        "topic_term_candidates.id",
    }
    assert {
        "artifacts.id",
        "get_captures.id",
        "get_url_states.url_id",
        "post_captures.id",
    }.issubset(EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE)
