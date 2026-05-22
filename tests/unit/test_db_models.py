import importlib.util
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import Base


def _load_migration(name: str):
    migration_path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / name
    spec = importlib.util.spec_from_file_location(name, migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_scheduler_cutover_migration():
    migration_path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0003_scheduler_control_plane_cutover.py"
    spec = importlib.util.spec_from_file_location("scheduler_control_plane_cutover_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_legacy_scheduler_tables(connection) -> None:
    connection.exec_driver_sql(
        "CREATE TABLE crawl_jobs (id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL)"
    )
    connection.exec_driver_sql(
        "CREATE TABLE crawl_frontier (id INTEGER PRIMARY KEY, crawl_job_id INTEGER, status TEXT, next_eligible_at TEXT)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX ix_frontier_job_status_next ON crawl_frontier (crawl_job_id, status, next_eligible_at)"
    )


@pytest.mark.parametrize(
    ("insert_sql", "expected_match"),
    [
        ("INSERT INTO crawl_jobs (id, workspace_id) VALUES (1, 1)", "crawl_jobs"),
        (
            "INSERT INTO crawl_frontier (id, crawl_job_id, status, next_eligible_at) VALUES (1, NULL, 'queued', NULL)",
            "crawl_frontier",
        ),
    ],
)
def test_scheduler_cutover_guard_rejects_non_empty_legacy_scheduler_tables(insert_sql: str, expected_match: str) -> None:
    migration = _load_scheduler_cutover_migration()
    engine = create_engine("sqlite:///:memory:")

    with engine.begin() as connection:
        _create_legacy_scheduler_tables(connection)
        connection.exec_driver_sql(insert_sql)

        original_get_bind = migration.op.get_bind
        migration.op.get_bind = lambda: connection
        try:
            with pytest.raises(RuntimeError, match=expected_match):
                migration._assert_legacy_scheduler_tables_are_empty()
        finally:
            migration.op.get_bind = original_get_bind


def test_scheduler_cutover_guard_allows_empty_legacy_scheduler_tables() -> None:
    migration = _load_scheduler_cutover_migration()
    engine = create_engine("sqlite:///:memory:")

    with engine.begin() as connection:
        _create_legacy_scheduler_tables(connection)

        original_get_bind = migration.op.get_bind
        migration.op.get_bind = lambda: connection
        try:
            migration._assert_legacy_scheduler_tables_are_empty()
        finally:
            migration.op.get_bind = original_get_bind


def test_core_tables_are_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "users" not in table_names
    assert "workspaces" not in table_names
    assert "workspace_members" not in table_names
    assert "plan_limits" not in table_names
    assert "access_tokens" not in table_names
    assert "audit_logs" not in table_names
    assert "apex_domains" in table_names
    assert "full_domains" in table_names
    assert "crawler_scripts" in table_names
    assert "script_trials" in table_names
    assert "script_routes" not in table_names
    assert "scheme_codes" in table_names
    assert "request_method_codes" in table_names
    assert "content_type_codes" in table_names
    assert "get_artifacts" in table_names
    assert "post_artifacts" in table_names
    assert "urls" in table_names
    assert "get_captures" in table_names
    assert "post_captures" in table_names
    assert "generated_script_runs" in table_names
    assert "generated_script_run_benchmarks" in table_names
    assert "generated_script_run_prompts" in table_names
    assert "generated_crawler_automation_requests" in table_names
    assert "capture_search_documents" in table_names
    assert "replay_urlkey_capture_index" in table_names
    assert "capture_payload_digest_index" in table_names
    assert "artifact_storage_deletion_approvals" in table_names
    assert "frontier_decision_audits" in table_names
    assert "frontier_leases" in table_names
    assert "frontier_result_commits" in table_names
    assert "frontier_worker_leases" in table_names
    assert "crawl_jobs" in table_names
    assert "frontier_attempts" in table_names
    assert "host_budget_states" in table_names
    assert "frontier_learning_events" in table_names
    assert "topic_link_edges" in table_names
    assert "crawl_frontier" not in table_names


def test_topic_learning_loop_tables_are_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "topic_scorer_versions" in table_names
    assert "topic_learning_runs" in table_names
    assert "branch_yield_metrics" in table_names


def test_frontier_strategy_version_table_is_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "frontier_strategy_versions" in table_names


def test_frontier_strategy_version_table_columns() -> None:
    table = Base.metadata.tables["frontier_strategy_versions"]
    assert {
        "name",
        "version",
        "status",
        "descriptor_json",
        "activated_at",
        "created_by_event_id",
        "metadata_json",
    }.issubset({column.name for column in table.c})
    assert table.c.version.nullable is False
    assert table.c.descriptor_json.nullable is False


def test_artifact_storage_deletion_approval_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["artifact_storage_deletion_approvals"]

    assert {
        "plan_id",
        "plan_digest",
        "decision",
        "approved_by",
        "approval_note",
        "candidate_delete_count",
        "blocked_referenced_count",
        "blocked_retention_count",
        "minimum_age_seconds",
        "plan_fingerprint_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.plan_id.nullable is False
    assert table.c.plan_digest.nullable is False
    assert table.c.decision.nullable is False
    assert any(index.name == "ix_artifact_storage_deletion_approvals_plan" for index in table.indexes)
    assert any(index.name == "ix_artifact_storage_deletion_approvals_decision_created" for index in table.indexes)


def test_pending_network_response_external_body_metadata_columns_and_indexes() -> None:
    table = Base.metadata.tables["pending_network_responses"]

    assert {
        "body_storage_backend",
        "body_storage_path",
        "body_digest",
        "body_compression_codec",
        "body_uncompressed_size",
        "body_compressed_size",
        "body_storage_json",
    }.issubset({column.name for column in table.c})
    assert table.c.body_bytes.nullable is False
    assert table.c.body_storage_backend.nullable is True
    assert table.c.body_storage_path.nullable is True
    assert table.c.body_digest.nullable is True
    assert table.c.body_uncompressed_size.nullable is True
    assert table.c.body_compressed_size.nullable is True
    assert any(
        index.name == "ix_pending_network_responses_body_digest"
        and [column.name for column in index.columns] == ["body_digest"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_pending_network_responses_body_storage_path"
        and [column.name for column in index.columns] == ["body_storage_backend", "body_storage_path"]
        for index in table.indexes
    )


def test_pending_network_response_external_body_metadata_migration_metadata() -> None:
    migration = _load_migration("0040_add_pending_response_external_body_metadata.py")
    assert migration.revision == "0040_add_pending_response_external_body_metadata"
    assert migration.down_revision == "0039_backfill_psl_apex_domains"
    migration_source = Path(migration.__file__).read_text()
    assert "ix_pending_network_responses_body_digest" in migration_source
    assert '"body_storage_backend", "body_storage_path"' in migration_source


def test_artifact_storage_deletion_approval_migration_metadata() -> None:
    migration = _load_migration("0038_add_artifact_storage_deletion_approvals.py")
    assert migration.revision == "0038_add_artifact_storage_deletion_approvals"
    assert migration.down_revision == "0037_add_capture_payload_digest_index"


def test_psl_apex_backfill_migration_metadata_and_mapping() -> None:
    migration = _load_migration("0039_backfill_psl_apex_domains.py")

    assert migration.revision == "0039_backfill_psl_apex_domains"
    assert migration.down_revision == "0038_add_artifact_storage_deletion_approvals"
    assert migration._canonical_domain_parts("forum.example.co.uk") == ("example.co.uk", "forum")
    assert migration._canonical_domain_parts("bar.github.io") == ("bar.github.io", None)
    assert migration._canonical_domain_parts("www.example.com") == ("example.com", "www")


def test_psl_apex_backfill_migration_merges_full_domain_references() -> None:
    migration = _load_migration("0039_backfill_psl_apex_domains.py")
    engine = create_engine("sqlite:///:memory:")

    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE apex_domains (
                id INTEGER PRIMARY KEY,
                apex_hostname TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL,
                seen_http BOOLEAN NOT NULL,
                seen_https BOOLEAN NOT NULL,
                crawl_count INTEGER NOT NULL,
                success_count INTEGER NOT NULL,
                failure_count INTEGER NOT NULL,
                cooldown_until TEXT,
                notes_json TEXT,
                created_at TEXT,
                updated_at TEXT,
                deleted_at TEXT,
                is_deleted BOOLEAN NOT NULL
            )
            """
        )
        connection.exec_driver_sql(
            """
            CREATE TABLE full_domains (
                id INTEGER PRIMARY KEY,
                apex_domain_id INTEGER NOT NULL,
                subdomain TEXT,
                created_at TEXT,
                updated_at TEXT,
                deleted_at TEXT,
                is_deleted BOOLEAN NOT NULL
            )
            """
        )
        connection.exec_driver_sql("CREATE TABLE urls (id INTEGER PRIMARY KEY, full_domain_id INTEGER NOT NULL)")
        connection.exec_driver_sql(
            """
            CREATE TABLE frontier_ready_queue (
                id INTEGER PRIMARY KEY,
                full_domain_id INTEGER NOT NULL,
                apex_domain_id INTEGER NOT NULL,
                updated_at TEXT
            )
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO apex_domains (
                id, apex_hostname, status, seen_http, seen_https, crawl_count, success_count,
                failure_count, cooldown_until, notes_json, created_at, updated_at, deleted_at, is_deleted
            )
            VALUES
                (1, 'co.uk', 'active', 1, 1, 0, 0, 0, NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL, 0),
                (2, 'example.co.uk', 'active', 1, 1, 0, 0, 0, NULL, NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL, 0)
            """
        )
        connection.exec_driver_sql(
            """
            INSERT INTO full_domains (id, apex_domain_id, subdomain, created_at, updated_at, deleted_at, is_deleted)
            VALUES
                (1, 1, 'forum.example', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL, 0),
                (2, 2, 'forum', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, NULL, 0)
            """
        )
        connection.exec_driver_sql("INSERT INTO urls (id, full_domain_id) VALUES (10, 1)")
        connection.exec_driver_sql(
            "INSERT INTO frontier_ready_queue (id, full_domain_id, apex_domain_id, updated_at) VALUES (20, 1, 1, CURRENT_TIMESTAMP)"
        )

        original_op = migration.op
        migration.op = type("Op", (), {"get_bind": staticmethod(lambda: connection)})()
        try:
            migration.upgrade()
        finally:
            migration.op = original_op

        url_full_domain_id = connection.exec_driver_sql("SELECT full_domain_id FROM urls WHERE id = 10").scalar_one()
        ready_row = connection.exec_driver_sql(
            "SELECT full_domain_id, apex_domain_id FROM frontier_ready_queue WHERE id = 20"
        ).one()
        source_deleted = connection.exec_driver_sql("SELECT is_deleted FROM full_domains WHERE id = 1").scalar_one()

    assert url_full_domain_id == 2
    assert tuple(ready_row) == (2, 2)
    assert bool(source_deleted) is True


def test_frontier_strategy_version_migration_metadata() -> None:
    migration = _load_migration("0029_add_frontier_strategy_versions.py")
    assert migration.revision == "0029_add_frontier_strategy_versions"
    assert migration.down_revision == "0028_add_topic_learning_loop_tables"


def test_frontier_worker_lease_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["frontier_worker_leases"]

    assert {
        "worker_id",
        "shard_id",
        "host_partition_id",
        "lease_generation",
        "status",
        "acquired_at",
        "renewed_at",
        "expires_at",
        "lease_duration_seconds",
        "heartbeat_interval_seconds",
        "transition_count",
        "worker_set_hash",
        "lease_json",
    }.issubset({column.name for column in table.c})
    assert table.c.worker_id.nullable is False
    assert table.c.shard_id.nullable is False
    assert table.c.lease_generation.nullable is False
    assert table.c.expires_at.nullable is False
    assert any(index.name == "ix_frontier_worker_leases_status_expires" for index in table.indexes)
    assert any(
        index.name == "ix_frontier_worker_leases_worker_generation_status_expires"
        and [column.name for column in index.columns]
        == ["worker_id", "lease_generation", "status", "expires_at"]
        for index in table.indexes
    )
    assert any(
        constraint.name == "uq_frontier_worker_leases_shard"
        and {column.name for column in constraint.columns} == {"shard_id"}
        for constraint in table.constraints
    )


def test_frontier_worker_lease_migration_metadata() -> None:
    migration = _load_migration("0034_add_frontier_worker_leases.py")
    assert migration.revision == "0034_add_frontier_worker_leases"
    assert migration.down_revision == "0033_add_frontier_ready_queue"
    migration_source = Path(migration.__file__).read_text()
    assert "ix_frontier_worker_leases_worker_generation_status_expires" in migration_source
    assert '"worker_id", "lease_generation", "status", "expires_at"' in migration_source


def test_frontier_result_commit_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["frontier_result_commits"]

    assert {
        "commit_key",
        "frontier_lease_id",
        "frontier_attempt_id",
        "url_id",
        "attempt_status",
        "commit_status",
        "lease_token_hash_prefix",
        "committed_at",
        "commit_json",
    }.issubset({column.name for column in table.c})
    assert table.c.commit_key.nullable is False
    assert table.c.frontier_lease_id.nullable is False
    assert table.c.frontier_attempt_id.nullable is False
    assert table.c.url_id.nullable is False
    assert table.c.attempt_status.nullable is False
    assert table.c.commit_status.nullable is False
    assert table.c.committed_at.nullable is False
    assert table.c.commit_json.nullable is False
    assert any(
        constraint.name == "uq_frontier_result_commits_commit_key"
        and {column.name for column in constraint.columns} == {"commit_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_frontier_result_commits_lease_attempt_url_status"
        and [column.name for column in index.columns]
        == ["frontier_lease_id", "frontier_attempt_id", "url_id", "commit_status"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_frontier_result_commits_status_created"
        and [column.name for column in index.columns] == ["commit_status", "created_at"]
        for index in table.indexes
    )


def test_generated_crawler_automation_request_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_crawler_automation_requests"]

    assert {
        "run_key",
        "script_id",
        "latest_run_id",
        "automation_kind",
        "automation_status",
        "deployment_status",
        "trigger",
        "request_status",
        "requested_at",
        "request_json",
        "claimed_by_worker",
        "claimed_at",
        "claim_expires_at",
        "claim_token_hash",
        "claim_token_hash_prefix",
        "claim_count",
        "claim_json",
        "completed_at",
        "completion_status",
        "completion_json",
    }.issubset({column.name for column in table.c})
    assert table.c.run_key.nullable is False
    assert table.c.script_id.nullable is False
    assert table.c.automation_kind.nullable is False
    assert table.c.automation_status.nullable is False
    assert table.c.deployment_status.nullable is False
    assert table.c.trigger.nullable is False
    assert table.c.request_status.nullable is False
    assert table.c.requested_at.nullable is False
    assert table.c.request_json.nullable is False
    assert table.c.claimed_by_worker.nullable is True
    assert table.c.claimed_at.nullable is True
    assert table.c.claim_expires_at.nullable is True
    assert table.c.claim_token_hash.nullable is True
    assert table.c.claim_token_hash_prefix.nullable is True
    assert table.c.claim_count.nullable is False
    assert table.c.claim_json.nullable is True
    assert table.c.completed_at.nullable is True
    assert table.c.completion_status.nullable is True
    assert table.c.completion_json.nullable is True
    assert any(
        constraint.name == "uq_generated_crawler_automation_requests_run_key"
        and {column.name for column in constraint.columns} == {"run_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_kind_status"
        and [column.name for column in index.columns] == ["automation_kind", "request_status", "requested_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_status_requested"
        and [column.name for column in index.columns] == ["request_status", "requested_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_status_claim_expires"
        and [column.name for column in index.columns] == ["request_status", "claim_expires_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_worker_status_expires"
        and [column.name for column in index.columns] == ["claimed_by_worker", "request_status", "claim_expires_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_status_completed"
        and [column.name for column in index.columns] == ["request_status", "completed_at"]
        for index in table.indexes
    )


def test_generated_crawler_automation_request_migration_metadata() -> None:
    migration = _load_migration("0041_add_generated_crawler_automation_requests.py")
    assert migration.revision == "0041_add_generated_crawler_automation_requests"
    assert migration.down_revision == "0040_add_pending_response_external_body_metadata"
    migration_source = Path(migration.__file__).read_text()
    assert "uq_generated_crawler_automation_requests_run_key" in migration_source
    assert "ix_generated_crawler_automation_requests_kind_status" in migration_source
    assert "ix_generated_crawler_automation_requests_status_requested" in migration_source
    assert '"automation_kind", "request_status", "requested_at"' in migration_source


def test_generated_crawler_automation_request_claim_lease_migration_metadata() -> None:
    migration = _load_migration("0042_add_generated_crawler_automation_request_claim_lease.py")
    assert migration.revision == "0042_add_generated_crawler_automation_request_claim_lease"
    assert migration.down_revision == "0041_add_generated_crawler_automation_requests"
    migration_source = Path(migration.__file__).read_text()
    assert "claim_token_hash" in migration_source
    assert "claim_expires_at" in migration_source
    assert "ix_generated_crawler_automation_requests_status_claim_expires" in migration_source
    assert "ix_generated_crawler_automation_requests_worker_status_expires" in migration_source


def test_generated_crawler_automation_request_completion_migration_metadata() -> None:
    migration = _load_migration("0043_add_generated_crawler_automation_request_completion.py")
    assert migration.revision == "0043_add_generated_crawler_automation_request_completion"
    assert migration.down_revision == "0042_add_generated_crawler_automation_request_claim_lease"
    migration_source = Path(migration.__file__).read_text()
    assert "completed_at" in migration_source
    assert "completion_status" in migration_source
    assert "completion_json" in migration_source
    assert "ix_generated_crawler_automation_requests_status_completed" in migration_source


def test_frontier_ready_queue_topic_claim_columns_migration_metadata() -> None:
    migration = _load_migration("0044_add_frontier_ready_queue_topic_claim_columns.py")
    assert migration.revision == "0044_add_frontier_ready_queue_topic_claim_columns"
    assert migration.down_revision == "0043_add_generated_crawler_automation_request_completion"
    migration_source = Path(migration.__file__).read_text()
    assert "topic_score_bucket" in migration_source
    assert "branch_yield_score" in migration_source
    assert "ix_frontier_ready_queue_topic_claim_ordering" in migration_source
    assert "topic_score_bucket DESC" in migration_source
    assert "branch_yield_score DESC" in migration_source


def test_frontier_ready_queue_global_claim_ordering_migration_metadata() -> None:
    migration = _load_migration("0045_add_global_ready_queue_claim_ordering.py")
    assert migration.revision == "0045_add_global_ready_queue_claim_ordering"
    assert migration.down_revision == "0044_add_frontier_ready_queue_topic_claim_columns"
    migration_source = Path(migration.__file__).read_text()
    assert "ix_frontier_ready_queue_global_topic_claim_ordering" in migration_source
    assert "ready_bucket" in migration_source
    assert "topic_score_bucket DESC" in migration_source
    assert "branch_yield_score DESC" in migration_source
    assert "shard_id" in migration_source


def test_replay_urlkey_capture_index_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["replay_urlkey_capture_index"]

    assert {
        "urlkey_hash_prefix",
        "urlkey",
        "timestamp",
        "capture_datetime",
        "capture_kind",
        "capture_id",
        "url_id",
        "http_status",
        "mime",
        "digest",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.urlkey_hash_prefix.nullable is False
    assert table.c.urlkey.nullable is False
    assert table.c.timestamp.nullable is False
    assert table.c.capture_datetime.nullable is False
    assert table.c.capture_kind.nullable is False
    assert table.c.capture_id.nullable is False
    assert any(
        constraint.name == "uq_replay_urlkey_capture_index_capture"
        and {column.name for column in constraint.columns} == {"capture_kind", "capture_id"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_replay_urlkey_capture_index_lookup"
        and [column.name for column in index.columns]
        == ["urlkey_hash_prefix", "urlkey", "timestamp", "capture_kind", "capture_id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_replay_urlkey_capture_index_capture_datetime"
        and [column.name for column in index.columns] == ["capture_datetime"]
        for index in table.indexes
    )


def test_replay_urlkey_capture_index_migration_metadata() -> None:
    migration = _load_migration("0036_add_replay_urlkey_capture_index.py")
    assert migration.revision == "0036_add_replay_urlkey_capture_index"
    assert migration.down_revision == "0035_add_frontier_result_commits"
    migration_source = Path(migration.__file__).read_text()
    assert "ix_replay_urlkey_capture_index_lookup" in migration_source
    assert '"urlkey_hash_prefix", "urlkey", "timestamp", "capture_kind", "capture_id"' in migration_source


def test_capture_payload_digest_index_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["capture_payload_digest_index"]

    assert {
        "payload_digest",
        "digest_prefix",
        "shard_id",
        "content_length",
        "content_length_bucket_bytes",
        "content_type_code",
        "capture_kind",
        "capture_id",
        "artifact_id",
        "captured_at",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.payload_digest.nullable is False
    assert table.c.digest_prefix.nullable is False
    assert table.c.shard_id.nullable is False
    assert table.c.content_length.nullable is False
    assert table.c.content_length_bucket_bytes.nullable is False
    assert table.c.capture_kind.nullable is False
    assert table.c.capture_id.nullable is False
    assert table.c.artifact_id.nullable is False
    assert table.c.captured_at.nullable is False
    assert any(
        constraint.name == "uq_capture_payload_digest_index_capture"
        and {column.name for column in constraint.columns} == {"capture_kind", "capture_id"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_capture_payload_digest_index_lookup"
        and [column.name for column in index.columns]
        == ["digest_prefix", "payload_digest", "content_length", "captured_at", "capture_kind", "capture_id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_capture_payload_digest_index_shard"
        and [column.name for column in index.columns] == ["shard_id", "digest_prefix", "captured_at"]
        for index in table.indexes
    )


def test_capture_payload_digest_index_migration_metadata() -> None:
    migration = _load_migration("0037_add_capture_payload_digest_index.py")
    assert migration.revision == "0037_add_capture_payload_digest_index"
    assert migration.down_revision == "0036_add_replay_urlkey_capture_index"
    migration_source = Path(migration.__file__).read_text()
    assert "ix_capture_payload_digest_index_lookup" in migration_source
    assert '"digest_prefix", "payload_digest", "content_length", "captured_at", "capture_kind", "capture_id"' in migration_source


def test_frontier_result_commit_migration_metadata() -> None:
    migration = _load_migration("0035_add_frontier_result_commits.py")
    assert migration.revision == "0035_add_frontier_result_commits"
    assert migration.down_revision == "0034_add_frontier_worker_leases"
    migration_source = Path(migration.__file__).read_text()
    assert "uq_frontier_result_commits_commit_key" in migration_source
    assert "ix_frontier_result_commits_lease_attempt_url_status" in migration_source
    assert '"frontier_lease_id", "frontier_attempt_id", "url_id", "commit_status"' in migration_source
    assert "ix_frontier_result_commits_status_created" in migration_source
    assert '"commit_status", "created_at"' in migration_source


def test_topic_learning_loop_table_columns() -> None:
    scorer = Base.metadata.tables["topic_scorer_versions"]
    assert {
        "version",
        "status",
        "base_version",
        "scorer_kind",
        "weights_json",
        "thresholds_json",
        "evaluation_report_json",
        "created_by_event_id",
        "activated_at",
        "metadata_json",
    }.issubset(set(scorer.columns.keys()))

    run = Base.metadata.tables["topic_learning_runs"]
    assert {
        "status",
        "base_scorer_version",
        "candidate_scorer_version",
        "training_snapshot_json",
        "evaluation_report_json",
        "auto_activation_decision_json",
        "created_event_id",
        "finished_at",
        "error_json",
    }.issubset(set(run.columns.keys()))

    metric = Base.metadata.tables["branch_yield_metrics"]
    assert {
        "scope_type",
        "scope_key",
        "source_url_id",
        "host_key",
        "path_signature",
        "selected_count",
        "success_count",
        "failure_count",
        "strong_label_count",
        "weak_label_count",
        "irrelevant_label_count",
        "average_topic_score",
        "yield_score",
        "last_observed_at",
        "scorer_version",
        "metadata_json",
    }.issubset(set(metric.columns.keys()))


def test_topic_learning_loop_branch_yield_metric_version_contract() -> None:
    metric = Base.metadata.tables["branch_yield_metrics"]

    assert metric.c.scorer_version.nullable is False
    assert any(
        constraint.name == "uq_branch_yield_metrics_scope_version"
        and {column.name for column in constraint.columns} == {"scope_type", "scope_key", "scorer_version"}
        for constraint in metric.constraints
    )


def test_topic_learning_loop_indexes_are_registered() -> None:
    metric = Base.metadata.tables["branch_yield_metrics"]
    scorer = Base.metadata.tables["topic_scorer_versions"]

    assert "ix_branch_yield_metrics_yield" in {index.name for index in metric.indexes}
    assert "ix_topic_scorer_versions_kind_status" in {index.name for index in scorer.indexes}


def test_topic_learning_loop_migration_metadata() -> None:
    migration = _load_migration("0028_add_topic_learning_loop_tables.py")
    assert migration.revision == "0028_add_topic_learning_loop_tables"
    assert migration.down_revision == "0027_add_frontier_learning_events"


def test_initial_migration_creates_session_credentials_before_capture_tables() -> None:
    migration = _load_migration("0001_initial_schema.py")
    created_tables: list[str] = []

    class OpRecorder:
        def create_table(self, table_name: str, *args, **kwargs) -> None:
            created_tables.append(table_name)

        def create_index(self, *args, **kwargs) -> None:
            return None

    original_op = migration.op
    migration.op = OpRecorder()
    try:
        migration.upgrade()
    finally:
        migration.op = original_op

    session_credentials_index = created_tables.index("session_credentials")
    assert session_credentials_index < created_tables.index("get_captures")
    assert session_credentials_index < created_tables.index("post_captures")


def test_script_status_enum_uses_validated_name() -> None:
    assert [status.value for status in ScriptStatus] == ["draft", "trial", "validated", "active", "disabled"]
    assert not hasattr(ScriptStatus, "REVIEWED")


def test_sqlalchemy_enum_columns_store_public_values() -> None:
    expected_values = {
        ("crawler_scripts", "status"): ["draft", "trial", "validated", "active", "disabled"],
        ("script_trials", "ddl_mode"): ["simulate", "enabled"],
        ("get_captures", "trigger_type"): ["seed", "recrawl", "plugin", "manual"],
        ("get_captures", "status"): ["pending", "running", "completed", "failed"],
        ("post_captures", "trigger_type"): ["seed", "recrawl", "plugin", "manual"],
        ("post_captures", "status"): ["pending", "running", "completed", "failed"],
        ("browser_sessions", "status"): ["active", "completed", "failed"],
        ("route_package_trial_runs", "status"): ["running", "promoted", "rejected"],
        ("route_package_blocked_urls", "status"): ["blocked_trial_quota", "released", "fallback"],
    }

    for (table_name, column_name), values in expected_values.items():
        assert Base.metadata.tables[table_name].columns[column_name].type.enums == values


def test_url_table_exposes_latest_execution_state_columns() -> None:
    url_columns = set(Base.metadata.tables["urls"].columns.keys())

    assert "last_attempted_at" in url_columns
    assert "last_success_at" in url_columns
    assert "last_capture_id" in url_columns
    assert "last_http_status" in url_columns
    assert "last_error_kind" in url_columns
    assert "consecutive_failures" in url_columns
    assert "last_result_kind" not in url_columns


def test_codebook_timestamp_alignment_migration_metadata() -> None:
    migration = _load_migration("0020_add_codebook_created_at.py")

    assert migration.revision == "0020_add_codebook_created_at"
    assert migration.down_revision == "0019_add_frontier_leases"


def test_domain_route_packages_migration_metadata() -> None:
    migration = _load_migration("0005_add_domain_route_packages.py")
    assert migration.revision == "0005_add_domain_route_packages"
    assert migration.down_revision == "0004_add_route_spec_bundles"


def test_domain_route_packages_table_registered() -> None:
    assert "domain_route_packages" in Base.metadata.tables


def test_route_spec_bundles_compatibility_migration_exists() -> None:
    migration = _load_migration("0004_add_route_spec_bundles.py")
    assert migration.revision == "0004_add_route_spec_bundles"
    assert migration.down_revision == "0003_scheduler_control_plane_cutover"
    assert callable(migration.upgrade)
    assert callable(migration.downgrade)


def test_route_package_trial_staging_migration_metadata() -> None:
    migration = _load_migration("0006_add_route_package_trial_staging.py")
    assert migration.revision == "0006_add_route_package_trial_staging"
    assert migration.down_revision == "0005_add_domain_route_packages"


def test_route_package_trial_staging_migration_reuses_created_postgresql_enums() -> None:
    migration_path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0006_add_route_package_trial_staging.py"
    migration_source = migration_path.read_text()

    assert "postgresql.ENUM" in migration_source
    assert "create_type=False" in migration_source


def test_route_package_status_alignment_migration_metadata() -> None:
    migration = _load_migration("0007_align_route_package_status_names.py")
    assert migration.revision == "0007_align_route_package_status_names"
    assert migration.down_revision == "0006_add_route_package_trial_staging"


def test_script_status_alignment_migration_metadata() -> None:
    migration = _load_migration("0008_align_script_status_names.py")
    assert migration.revision == "0008_align_script_status_names"
    assert migration.down_revision == "0007_align_route_package_status_names"


def test_identity_workspace_cleanup_migration_metadata() -> None:
    migration = _load_migration("0009_cleanup_identity_workspace_schema.py")

    assert migration.revision == "0009_cleanup_identity_workspace_schema"
    assert migration.down_revision == "0008_align_script_status_names"


def test_generated_script_runs_migration_metadata() -> None:
    migration = _load_migration("0011_add_generated_script_runs.py")

    assert migration.revision == "0011_add_generated_script_runs"
    assert migration.down_revision == "0010_drop_script_routes"


def test_generated_script_runs_table_exposes_auditable_lineage_columns() -> None:
    table = Base.metadata.tables["generated_script_runs"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "script_id",
        "provider",
        "pipeline_stage",
        "status",
        "model",
        "provider_id",
        "provider_name",
        "base_url",
        "wire_api",
        "acceptance_status",
        "acceptance_reason",
        "samples_json",
        "sample_summaries_json",
        "profile_json",
        "generation_json",
        "evaluation_json",
        "lineage_json",
        "created_at",
    }.issubset(columns)


def test_generated_script_run_benchmarks_migration_metadata() -> None:
    migration = _load_migration("0012_add_generated_script_run_benchmarks.py")

    assert migration.revision == "0012_add_generated_script_run_benchmarks"
    assert migration.down_revision == "0011_add_generated_script_runs"


def test_generated_script_run_benchmarks_table_exposes_trial_evidence_columns() -> None:
    table = Base.metadata.tables["generated_script_run_benchmarks"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "run_id",
        "trial_index",
        "url",
        "success",
        "capture_kind",
        "capture_id",
        "error_kind",
        "error",
        "result_json",
        "created_at",
    }.issubset(columns)


def test_generated_script_run_prompts_migration_metadata() -> None:
    migration = _load_migration("0013_add_generated_script_run_prompts.py")

    assert migration.revision == "0013_add_generated_script_run_prompts"
    assert migration.down_revision == "0012_add_generated_script_run_benchmarks"


def test_generated_script_run_prompts_table_exposes_prompt_version_columns() -> None:
    table = Base.metadata.tables["generated_script_run_prompts"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "run_id",
        "stage",
        "prompt_key",
        "prompt_version",
        "schema_name",
        "instructions",
        "response_schema_json",
        "created_at",
    }.issubset(columns)


def test_generated_script_benchmark_datasets_migration_metadata() -> None:
    migration = _load_migration("0014_add_generated_script_benchmark_datasets.py")

    assert migration.revision == "0014_add_generated_script_benchmark_datasets"
    assert migration.down_revision == "0013_add_generated_script_run_prompts"


def test_route_package_trial_acceptance_scoring_migration_metadata() -> None:
    migration = _load_migration("0015_add_route_package_trial_acceptance_scoring.py")

    assert migration.revision == "0015_add_route_package_trial_acceptance_scoring"
    assert migration.down_revision == "0014_add_generated_script_benchmark_datasets"


def test_generated_script_run_sample_summaries_migration_metadata() -> None:
    migration = _load_migration("0016_add_generated_script_run_sample_summaries.py")

    assert migration.revision == "0016_add_generated_script_run_sample_summaries"
    assert migration.down_revision == "0015_add_route_package_trial_acceptance_scoring"


def test_capture_search_documents_migration_metadata() -> None:
    migration = _load_migration("0017_add_capture_search_documents.py")

    assert migration.revision == "0017_add_capture_search_documents"
    assert migration.down_revision == "0016_add_generated_script_run_sample_summaries"


def test_frontier_decision_audits_migration_metadata() -> None:
    migration = _load_migration("0018_add_frontier_decision_audits.py")

    assert migration.revision == "0018_add_frontier_decision_audits"
    assert migration.down_revision == "0017_add_capture_search_documents"


def test_frontier_leases_migration_metadata() -> None:
    migration = _load_migration("0019_add_frontier_leases.py")

    assert migration.revision == "0019_add_frontier_leases"
    assert migration.down_revision == "0018_add_frontier_decision_audits"


def test_topic_frontier_tables_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "topic_frontier_states" in table_names
    assert "topic_page_labels" in table_names
    assert "topic_link_observations" in table_names
    assert "topic_link_edges" in table_names
    assert "topic_term_candidates" in table_names
    assert "topic_term_approvals" in table_names
    assert "topic_training_examples" in table_names


def test_topic_link_edge_table_exposes_compact_graph_columns() -> None:
    table = Base.metadata.tables["topic_link_edges"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "source_url_id",
        "target_url_id",
        "observation_count",
        "first_observed_at",
        "last_observed_at",
        "last_topic_score",
        "max_topic_score",
        "last_scorer_version",
        "created_at",
        "updated_at",
    }.issubset(columns)
    assert table.c.source_url_id.nullable is False
    assert table.c.target_url_id.nullable is False
    assert table.c.observation_count.nullable is False
    assert any(
        constraint.name == "uq_topic_link_edges_source_target"
        and {column.name for column in constraint.columns} == {"source_url_id", "target_url_id"}
        for constraint in table.constraints
    )


def test_topic_link_edge_indexes_support_source_target_and_score_lookup() -> None:
    table = Base.metadata.tables["topic_link_edges"]

    assert {
        "ix_topic_link_edges_source",
        "ix_topic_link_edges_target",
        "ix_topic_link_edges_target_score",
    }.issubset({index.name for index in table.indexes})


def test_topic_frontier_state_table_exposes_scheduler_state_columns() -> None:
    table = Base.metadata.tables["topic_frontier_states"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "url_id",
        "discovered_at",
        "discovery_depth",
        "discovery_source_url_id",
        "discovery_source_capture_kind",
        "discovery_source_capture_id",
        "crawl_status",
        "priority_score",
        "topic_score",
        "uncertainty_score",
        "score_breakdown_json",
        "suppression_reason",
        "retry_after",
        "revisit_after",
        "next_eligible_at",
        "last_selected_at",
        "selected_count",
        "success_count",
        "failure_count",
        "last_render_mode",
        "last_content_signature",
        "duplicate_cluster_key",
        "metadata_json",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_topic_frontier_state_indexes_duplicate_cluster_key_for_compact_dedupe_lookup() -> None:
    table = Base.metadata.tables["topic_frontier_states"]

    assert "ix_topic_frontier_states_duplicate_cluster" in {index.name for index in table.indexes}


def test_topic_frontier_state_indexes_next_eligible_at_for_compact_ready_scan() -> None:
    table = Base.metadata.tables["topic_frontier_states"]

    assert "ix_topic_frontier_states_status_next_eligible_priority" in {index.name for index in table.indexes}


def test_topic_frontier_migration_metadata() -> None:
    migration = _load_migration("0024_add_topic_frontier_state_table.py")
    assert migration.revision == "0024_add_topic_frontier_state_table"
    assert migration.down_revision == "0023_add_topic_frontier_review_tables"


def test_topic_frontier_review_migration_metadata() -> None:
    migration = _load_migration("0023_add_topic_frontier_review_tables.py")
    assert migration.revision == "0023_add_topic_frontier_review_tables"
    assert migration.down_revision == "0022_add_pending_network_responses"


def test_alembic_revision_graph_loads_global_ready_queue_claim_ordering_head() -> None:
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("path_separator", "os")
    script = ScriptDirectory.from_config(config)

    assert "0045_add_global_ready_queue_claim_ordering" in script.get_heads()


def test_topic_frontier_duplicate_cluster_index_migration_metadata() -> None:
    migration = _load_migration("0030_add_topic_frontier_duplicate_cluster_index.py")
    assert migration.revision == "0030_add_topic_frontier_duplicate_cluster_index"
    assert migration.down_revision == "0029_add_frontier_strategy_versions"


def test_topic_link_edges_migration_metadata() -> None:
    migration = _load_migration("0031_add_topic_link_edges.py")
    assert migration.revision == "0031_add_topic_link_edges"
    assert migration.down_revision == "0030_add_topic_frontier_duplicate_cluster_index"


def test_topic_frontier_next_eligible_migration_metadata() -> None:
    migration = _load_migration("0032_add_topic_frontier_next_eligible_at.py")
    assert migration.revision == "0032_add_topic_frontier_next_eligible_at"
    assert migration.down_revision == "0031_add_topic_link_edges"


def test_frontier_ready_queue_table_exposes_hot_queue_key_columns() -> None:
    table = Base.metadata.tables["frontier_ready_queue"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "url_id",
        "topic_frontier_state_id",
        "apex_domain_id",
        "full_domain_id",
        "shard_id",
        "ready_bucket",
        "ready_at",
        "priority_desc",
        "priority_score",
        "crawl_status",
        "eligible_by_domain",
        "suppression_hint",
        "should_render",
        "canonical_hash_prefix",
        "host_hash_prefix",
        "row_key_json",
        "created_at",
        "updated_at",
    }.issubset(columns)
    assert table.c.url_id.nullable is False
    assert table.c.shard_id.nullable is False
    assert table.c.ready_bucket.nullable is False
    assert table.c.ready_at.nullable is False
    assert table.c.priority_desc.nullable is False


def test_frontier_ready_queue_indexes_support_shard_ready_claims_and_url_sync() -> None:
    table = Base.metadata.tables["frontier_ready_queue"]

    assert {
        "uq_frontier_ready_queue_url",
        "ix_frontier_ready_queue_ready_claim",
        "ix_frontier_ready_queue_topic_claim_ordering",
        "ix_frontier_ready_queue_global_topic_claim_ordering",
        "ix_frontier_ready_queue_state",
        "ix_frontier_ready_queue_apex",
    }.issubset({item.name for item in (*table.indexes, *table.constraints)})


def test_frontier_ready_queue_migration_metadata() -> None:
    migration = _load_migration("0033_add_frontier_ready_queue.py")
    assert migration.revision == "0033_add_frontier_ready_queue"
    assert migration.down_revision == "0032_add_topic_frontier_next_eligible_at"


def test_frontier_job_and_attempt_migration_metadata() -> None:
    migration = _load_migration("0025_add_frontier_jobs_and_attempts.py")
    assert migration.revision == "0025_add_frontier_jobs_and_attempts"
    assert migration.down_revision == "0024_add_topic_frontier_state_table"


def test_host_budget_state_migration_metadata() -> None:
    migration = _load_migration("0026_add_host_budget_states.py")
    assert migration.revision == "0026_add_host_budget_states"
    assert migration.down_revision == "0025_add_frontier_jobs_and_attempts"


def test_frontier_learning_event_migration_metadata() -> None:
    migration = _load_migration("0027_add_frontier_learning_events.py")
    assert migration.revision == "0027_add_frontier_learning_events"
    assert migration.down_revision == "0026_add_host_budget_states"


def test_capture_search_documents_table_exposes_index_columns() -> None:
    table = Base.metadata.tables["capture_search_documents"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "capture_kind",
        "capture_id",
        "url_id",
        "final_url",
        "original_url",
        "http_status",
        "captured_at",
        "document",
        "indexed_fields_json",
        "content_hash",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_frontier_decision_audits_table_exposes_run_next_evidence_columns() -> None:
    table = Base.metadata.tables["frontier_decision_audits"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "decision_kind",
        "status",
        "reason",
        "selected_url_id",
        "selected_url",
        "selected_status",
        "decision_json",
        "counts_json",
        "result_json",
        "created_at",
    }.issubset(columns)


def test_frontier_leases_table_exposes_synchronous_lease_lifecycle_columns() -> None:
    table = Base.metadata.tables["frontier_leases"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "url_id",
        "url",
        "lease_token",
        "status",
        "expires_at",
        "finished_at",
        "result_json",
        "created_at",
    }.issubset(columns)


def test_crawl_jobs_table_exposes_frontier_run_control_columns() -> None:
    table = Base.metadata.tables["crawl_jobs"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "name",
        "status",
        "topic",
        "objective",
        "frontier_strategy",
        "scorer_version",
        "policy_snapshot_json",
        "seed_urls_json",
        "started_at",
        "paused_at",
        "finished_at",
        "stop_reason",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_frontier_attempts_table_exposes_selected_url_execution_fact_columns() -> None:
    table = Base.metadata.tables["frontier_attempts"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "crawl_job_id",
        "url_id",
        "topic_frontier_state_id",
        "frontier_lease_id",
        "status",
        "selected_priority",
        "selected_topic_score",
        "selected_uncertainty_score",
        "selected_frontier_status",
        "decision_reason",
        "host_budget_snapshot_json",
        "result_json",
        "error_kind",
        "error_message",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_host_budget_states_table_exposes_scheduler_budget_columns() -> None:
    table = Base.metadata.tables["host_budget_states"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "apex_domain_id",
        "host_key",
        "status",
        "cooldown_until",
        "recent_success_count",
        "recent_failure_count",
        "crawl_count",
        "in_flight_count",
        "allowed_concurrency",
        "rolling_latency_ms",
        "rolling_yield_score",
        "last_success_at",
        "last_failure_at",
        "last_policy_update_source",
        "metadata_json",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_frontier_learning_events_table_exposes_append_only_review_columns() -> None:
    table = Base.metadata.tables["frontier_learning_events"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "event_type",
        "source",
        "reviewed",
        "reviewed_at",
        "reviewer",
        "review_status",
        "review_note",
        "url_id",
        "topic_frontier_state_id",
        "frontier_attempt_id",
        "crawl_job_id",
        "host_budget_state_id",
        "scorer_version",
        "policy_version",
        "effective_at",
        "supersedes_event_id",
        "relates_to_event_id",
        "before_json",
        "after_json",
        "evidence_json",
        "created_at",
    }.issubset(columns)


def test_generated_script_benchmark_dataset_tables_expose_reusable_url_records() -> None:
    dataset_table = Base.metadata.tables["generated_script_benchmark_datasets"]
    url_table = Base.metadata.tables["generated_script_benchmark_urls"]

    assert {
        "id",
        "name",
        "description",
        "apex_domain",
        "source",
        "metadata_json",
        "created_at",
    }.issubset(set(dataset_table.columns.keys()))
    assert {
        "id",
        "dataset_id",
        "url",
        "expected_capture_kind",
        "metadata_json",
        "created_at",
    }.issubset(set(url_table.columns.keys()))


def test_identity_workspace_cleanup_migration_declares_removed_objects() -> None:
    migration = _load_migration("0009_cleanup_identity_workspace_schema.py")

    assert migration.LEGACY_IDENTITY_TABLES == (
        "audit_logs",
        "access_tokens",
        "plan_limits",
        "workspace_members",
        "workspaces",
        "users",
    )
    assert set(migration.LEGACY_WORKSPACE_COLUMNS) == {
        ("apex_domains", "workspace_id"),
        ("full_domains", "workspace_id"),
        ("get_artifacts", "workspace_id"),
        ("post_artifacts", "workspace_id"),
        ("urls", "workspace_id"),
        ("get_captures", "workspace_id"),
        ("post_captures", "workspace_id"),
        ("browser_sessions", "workspace_id"),
        ("browser_sessions", "user_id"),
        ("browser_session_events", "workspace_id"),
        ("session_credentials", "workspace_id"),
        ("session_credentials", "user_id"),
        ("script_routes", "workspace_id"),
        ("script_routes", "created_by"),
        ("script_routes", "reviewed_by"),
    }


def test_identity_workspace_cleanup_migration_drops_script_reviewer_column() -> None:
    migration = _load_migration("0009_cleanup_identity_workspace_schema.py")
    calls: list[tuple[str, str, tuple[object, ...]]] = []

    class BatchRecorder:
        def __init__(self, table_name: str) -> None:
            self.table_name = table_name

        def __enter__(self) -> "BatchRecorder":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def __getattr__(self, name: str):
            def record(*args: object, **_kwargs: object) -> None:
                calls.append((self.table_name, name, args))

            return record

    class OpRecorder:
        def batch_alter_table(self, table_name: str) -> BatchRecorder:
            return BatchRecorder(table_name)

        def __getattr__(self, name: str):
            def record(*args: object, **_kwargs: object) -> None:
                calls.append(("", name, args))

            return record

    original_op = migration.op
    original_is_postgresql = migration._is_postgresql
    migration.op = OpRecorder()
    migration._is_postgresql = lambda: False
    try:
        migration.upgrade()
    finally:
        migration.op = original_op
        migration._is_postgresql = original_is_postgresql

    assert calls.count(("crawler_scripts", "drop_column", ("reviewed_by",))) == 1
