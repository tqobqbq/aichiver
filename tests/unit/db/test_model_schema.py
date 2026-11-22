"""Whole-schema type, time, and identity contracts."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import Enum

from aichiver.db.enums import (
    ApexDomainStatus,
    GetUrlErrorKind,
    LlmOperation,
    LlmState, LlmJobState, LlmJobPhase,
    PageDiscoveryLabel,
    PageLabelSource,
    TopicPageLabel,
    UrlKind,
    LabelArm,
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


EXPECTED_SIGNED_INTEGER_COLUMNS = {
    SignedInt16: {
        "apex_domains.automatic_authoring_count",
        "content_type_codes.id",
        "crawl_plans.consecutive_failures",
        "get_captures.content_type_code",
        "get_captures.http_status",
        "get_url_states.last_http_status",
        "get_url_states.epistemic",
        "get_url_states.page_pct",
        "get_url_states.best_parent_pct",
        "get_url_states.frontier_rank",
        "get_url_states.admission_propensity",
        "get_url_states.processing_consecutive_failures",
        "get_url_states.score",
        "post_captures.content_type_code",
        "post_captures.http_status",
        "post_urls.request_content_type_code",
        "site_ai_authoring_policy.id",
        "site_accounts.account_id",
        "llm_execution_policy.id",
        "llm_scheduler_state.id",
        "sweep_state.id",
    },
    SignedInt32: {
        "capture_requests.id",
        "capture_requests.url_id",
        "capture_requests.full_domain_id",
        "apex_blacklist.apex_domain_id",
        "apex_domains.id",
        "apex_domains.failure_count",
        "apex_domains.success_count",
        "apex_domains.site_ai_package_id",
        "apex_rate_limit_policies.apex_domain_id",
        "apex_rate_limit_windows.apex_domain_id",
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
        "authoring_workflows.activation_expected_current_package_id",
        "authoring_workflows.apex_domain_id",
        "authoring_workflows.claim_epoch",
        "authoring_workflows.conversation_id",
        "authoring_workflows.id",
        "authoring_workflows.llm_job_id",
        "llm_jobs.id",
        "llm_jobs.workflow_id",
        "authoring_workflows.review_rounds",
        "authoring_workflows.target_package_id",
        "authoring_workflows.wait_for_apex_id",
        "llm_conversations.id",
        "llm_conversation_messages.id",
        "llm_conversation_messages.conversation_id",
        "llm_conversation_messages.job_id",
        "post_captures.url_id",
        "post_urls.full_domain_id",
        "post_urls.id",
        "runtime_failure_events.apex_domain_id",
        "runtime_failure_events.diagnosis_job_id",
        "site_accounts.apex_domain_id",
        "site_ai_authoring_policy.failure_weight",
        "site_ai_authoring_policy.success_weight",
        "site_ai_packages.id",
        "sweep_state.threshold_round",
        "topic_page_labels.url_id",
    },
    SignedInt64: {
        "artifact_files.written_bytes",
        "artifacts.id",
        "get_captures.artifact_id",
        "get_captures.id",
        "get_url_states.learning_capture_id",
        "post_captures.id",
        "post_captures.request_artifact_id",
        "post_captures.response_artifact_id",
        "runtime_failure_events.id",
        "sweep_state.cursor",
        "sweep_state.fixed_tail",
        "llm_scheduler_state.completed_cursor",
        "llm_scheduler_state.registered_tail",
        "topic_page_labels.capture_id",
    },
}

EXPECTED_CODED_ENUM_COLUMNS = {
    "llm_jobs.state": LlmJobState,
    "llm_jobs.phase": LlmJobPhase,
    "apex_domains.status": ApexDomainStatus,
    "get_captures.url_kind": UrlKind,
    "post_captures.url_kind": UrlKind,
    "get_url_states.discovered_kind": UrlKind,
    "get_url_states.response_kind": UrlKind,
    "topic_page_labels.arm": LabelArm,
    "get_url_states.last_fetch_error_kind": GetUrlErrorKind,
    "get_url_states.last_processing_error_kind": GetUrlErrorKind,
    "get_captures.error_kind": GetUrlErrorKind,
    "post_captures.error_kind": GetUrlErrorKind,
    "authoring_workflows.operation": LlmOperation,
    "authoring_workflows.state": LlmState,
    "topic_page_labels.label": TopicPageLabel,
    "topic_page_labels.discovery": PageDiscoveryLabel,
    "topic_page_labels.source": PageLabelSource,
}

EXPECTED_PROJECT_SECOND_COLUMNS = {
    False: {
        "capture_requests.created_at",
        "capture_requests.next_attempt_at",
        "crawl_plans.last_run_at",
        "get_url_states.last_fetch_attempted_at",
        "get_url_states.last_fetch_success_at",
        "get_url_states.last_processing_attempted_at",
        "sweep_state.sweep_started_at",
        "runtime_failure_events.occurred_at",
        "runtime_failure_events.superseded_at",
        "topic_page_labels.created_at",
        "llm_conversations.created_at",
        "llm_conversation_messages.created_at",
    },
    True: {
        "apex_rate_limit_windows.window_ends_at",
        "crawl_plans.next_run_at",
    },
}


def test_integer_aliases_name_the_exact_signed_postgresql_widths() -> None:
    assert SignedInt16 is sa.SmallInteger
    assert SignedInt32 is sa.Integer
    assert SignedInt64 is sa.BigInteger


def test_every_persisted_time_point_uses_project_second() -> None:
    actual = {False: set(), True: set()}
    defaults: set[str] = set()
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            assert not isinstance(
                column.type, sa.DateTime
            ), f"{table.name}.{column.name} stores a timestamp"
            if isinstance(column.type, ProjectSecond):
                identity = f"{table.name}.{column.name}"
                actual[column.type.deadline].add(identity)
                if column.server_default is not None:
                    assert str(column.server_default.arg) == PROJECT_SECOND_NOW_SQL
                    defaults.add(identity)

    assert actual == EXPECTED_PROJECT_SECOND_COLUMNS
    assert defaults == {"topic_page_labels.created_at", "runtime_failure_events.occurred_at", "capture_requests.created_at"}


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
                raise AssertionError(
                    f"{table.name}.{column.name} uses a PostgreSQL enum"
                )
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
