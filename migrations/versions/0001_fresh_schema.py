"""Create the one frozen Aichiver baseline.

The project has no deployed predecessor schema. This revision is therefore a
complete, explicit PostgreSQL 18+ snapshot: there are no compatibility,
backfill, downgrade, or runtime ORM-discovery paths.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_fresh_schema"
down_revision = None
branch_labels = None
depends_on = None

_SIGNED_INT_16 = sa.SmallInteger()
_SIGNED_INT_32 = sa.Integer()
_SIGNED_INT_64 = sa.BigInteger()
_FLOAT_64 = postgresql.DOUBLE_PRECISION()
_JSONB = postgresql.JSONB()
_HIGH_THROUGHPUT_SEQUENCE_CACHE = 1024
_PROJECT_SECOND_NOW = sa.text("public.aichiver_project_second(CURRENT_TIMESTAMP)")

_REQUIRE_POSTGRESQL_18_SQL = """
DO $aichiver_postgresql_version$
BEGIN
    IF current_setting('server_version_num')::integer < 180000 THEN
        RAISE EXCEPTION
            'Aichiver requires PostgreSQL 18 or newer (found %)',
            current_setting('server_version')
            USING ERRCODE = '0A000';
    END IF;
END;
$aichiver_postgresql_version$
"""

_CREATE_PROJECT_SECOND_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION public.aichiver_project_second(value timestamptz)
RETURNS integer
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
SET search_path = ''
AS $aichiver_project_second$
DECLARE
    encoded numeric;
BEGIN
    encoded := floor(
        EXTRACT(
            EPOCH FROM (
                value - TIMESTAMPTZ '2026-08-01 00:00:00+00'
            )
        )
    );
    IF encoded < 0 OR encoded > 2147483647 THEN
        RAISE EXCEPTION 'timestamp is outside the ProjectSecond horizon: %', value
            USING ERRCODE = '22003';
    END IF;
    RETURN encoded::integer;
END;
$aichiver_project_second$
"""

_REQUIRE_CONTROL_SCHEMA_SQL = """
DO $aichiver_control_schema$
DECLARE
    schema_owner oid;
    expected_owner oid;
BEGIN
    SELECT nspowner INTO schema_owner
    FROM pg_namespace
    WHERE nspname = 'aichiver_control';

    SELECT oid INTO expected_owner
    FROM pg_roles
    WHERE rolname = current_user;

    IF schema_owner IS DISTINCT FROM expected_owner THEN
        RAISE EXCEPTION
            'aichiver_control must be owned by the migration owner role';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_namespace n,
             LATERAL aclexplode(
                 COALESCE(n.nspacl, acldefault('n', n.nspowner))
             ) acl
        WHERE n.nspname = 'aichiver_control'
          AND acl.grantee <> n.nspowner
    ) THEN
        RAISE EXCEPTION
            'aichiver_control must not grant access to another role';
    END IF;
END;
$aichiver_control_schema$;
"""


def upgrade() -> None:
    op.execute(_REQUIRE_POSTGRESQL_18_SQL)
    # The execution latch is initialized by bootstrap, but its private schema
    # is part of the fresh deployment shape and is owned by the common project
    # owner selected by migrations/env.py.
    op.execute("CREATE SCHEMA IF NOT EXISTS aichiver_control")
    op.execute("REVOKE ALL ON SCHEMA aichiver_control FROM PUBLIC")
    op.execute(_REQUIRE_CONTROL_SCHEMA_SQL)
    # Scratch-schema builders may install the primitive before Alembic; the
    # frozen definition remains idempotent in that case.
    op.execute(_CREATE_PROJECT_SECOND_FUNCTION_SQL)

    # Heap columns are ordered by PostgreSQL alignment: 8-byte, 4-byte,
    # 2-byte, boolean, then varlena. Constraint/index key order is independent.
    op.create_table(
        "apex_rate_limit_windows",
        sa.Column("duration_seconds", _SIGNED_INT_32, nullable=False),
        sa.Column("window_ends_at", _SIGNED_INT_32, nullable=False),
        sa.Column("used_cost", _SIGNED_INT_32, nullable=False),
        sa.Column("apex_hostname", sa.String(255), nullable=False),
        sa.PrimaryKeyConstraint("apex_hostname", "duration_seconds"),
    )

    op.create_table(
        "artifact_files",
        sa.Column("written_bytes", _SIGNED_INT_64, nullable=False),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "content_type_codes",
        sa.Column("id", _SIGNED_INT_16, nullable=False),
        sa.Column("name", sa.Text(collation="C"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_content_type_codes_name"),
    )

    op.create_table(
        "site_ai_packages",
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("current_commit_oid", sa.String(64), nullable=True),
        sa.Column("frontend_registered_name", sa.String(120), nullable=True),
        sa.Column("frontend_static_root", sa.String(500), nullable=True),
        sa.CheckConstraint(
            "(current_commit_oid IS NULL OR current_commit_oid <> '') AND "
            "((id = 0 AND current_commit_oid IS NULL) OR "
            "(id <> 0 AND (NOT is_active OR current_commit_oid IS NOT NULL)))",
            name="ck_site_ai_packages_current_commit",
        ),
        sa.CheckConstraint(
            "(frontend_registered_name IS NULL) = (frontend_static_root IS NULL)",
            name="ck_site_ai_packages_frontend_shape",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_site_ai_packages_frontend_name",
        "site_ai_packages",
        ["frontend_registered_name"],
        unique=True,
        postgresql_where=sa.text("frontend_registered_name IS NOT NULL"),
    )

    op.create_table(
        "site_ai_frontend_release_manifests",
        sa.Column("package_id", _SIGNED_INT_32, nullable=False),
        sa.Column("package_revision", sa.String(43), nullable=False),
        sa.Column("source_revision", sa.String(128), nullable=False),
        sa.Column("registered_name", sa.String(120), nullable=True),
        sa.Column("static_root", sa.String(500), nullable=True),
        sa.Column("superseded_until", _SIGNED_INT_32, nullable=True),
        sa.CheckConstraint(
            "(registered_name IS NULL AND static_root IS NULL) OR "
            "(registered_name IS NOT NULL AND static_root IS NOT NULL)",
            name="ck_site_ai_frontend_release_manifest_shape",
        ),
        sa.ForeignKeyConstraint(
            ["package_id"],
            ["site_ai_packages.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("package_revision"),
    )
    op.create_index(
        "ix_site_ai_frontend_release_manifests_package_id",
        "site_ai_frontend_release_manifests",
        ["package_id"],
        unique=False,
    )

    op.create_table(
        "sweep_state",
        sa.Column("id", _SIGNED_INT_16, autoincrement=False, nullable=False),
        sa.Column("cursor", _SIGNED_INT_32, nullable=False),
        sa.Column("sweep_started_at", _SIGNED_INT_32, nullable=False),
        sa.Column("fixed_tail", _SIGNED_INT_32, nullable=False),
        sa.Column("threshold_round", _SIGNED_INT_32, nullable=False),
        sa.Column("urgency_policy_version", sa.String(64), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_sweep_state_singleton"),
        sa.CheckConstraint(
            "cursor >= 0",
            name="ck_sweep_state_cursor_non_negative",
        ),
        sa.CheckConstraint(
            "sweep_started_at >= 0",
            name="ck_sweep_state_started_project_second",
        ),
        sa.CheckConstraint(
            "fixed_tail >= 0",
            name="ck_sweep_state_fixed_tail_non_negative",
        ),
        sa.CheckConstraint(
            "cursor <= fixed_tail",
            name="ck_sweep_state_cursor_within_fixed_tail",
        ),
        sa.CheckConstraint(
            "threshold_round BETWEEN 0 AND 1000000",
            name="ck_sweep_state_threshold_range",
        ),
        sa.CheckConstraint(
            "length(urgency_policy_version) BETWEEN 1 AND 64",
            name="ck_sweep_state_policy_version_length",
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "topic_term_candidates",
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("is_approved", sa.Boolean(), nullable=True),
        sa.Column("term", sa.String(255), nullable=False),
        sa.Column("evidence_json", _JSONB, nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("term", name="uq_topic_term_candidates_term"),
    )
    op.create_index(
        "ix_topic_term_candidates_approval_term",
        "topic_term_candidates",
        ["is_approved", "term", "id"],
        unique=False,
    )

    op.create_table(
        "topic_keyword_matcher_state",
        sa.Column(
            "generation",
            _SIGNED_INT_64,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_16, autoincrement=False, nullable=False),
        sa.CheckConstraint(
            "id = 1",
            name="ck_topic_keyword_matcher_state_singleton",
        ),
        sa.CheckConstraint(
            "generation >= 0",
            name="ck_topic_keyword_matcher_state_generation_non_negative",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        "INSERT INTO topic_keyword_matcher_state (id, generation) VALUES (1, 0)"
    )

    op.create_table(
        "apex_domains",
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column(
            "site_ai_package_id",
            _SIGNED_INT_32,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("pending_site_ai_package_id", _SIGNED_INT_32, nullable=True),
        sa.Column(
            "status",
            _SIGNED_INT_16,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "site_ai_package_waiting",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("apex_hostname", sa.String(255), nullable=False),
        sa.ForeignKeyConstraint(
            ["site_ai_package_id"],
            ["site_ai_packages.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["pending_site_ai_package_id"],
            ["site_ai_packages.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("apex_hostname", name="uq_apex_domain_host"),
    )
    op.create_index(
        "ix_apex_domains_pending_site_ai_package_id",
        "apex_domains",
        ["pending_site_ai_package_id"],
        unique=False,
        postgresql_where=sa.text("pending_site_ai_package_id IS NOT NULL"),
    )
    op.create_index(
        "ix_apex_domains_site_ai_package_id",
        "apex_domains",
        ["site_ai_package_id"],
        unique=False,
    )

    op.create_table(
        "apex_blacklist",
        sa.Column("apex_domain_id", _SIGNED_INT_32, autoincrement=False, nullable=False),
        sa.ForeignKeyConstraint(
            ["apex_domain_id"],
            ["apex_domains.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("apex_domain_id"),
    )

    op.create_table(
        "artifacts",
        sa.Column("id", _SIGNED_INT_64, autoincrement=False, nullable=False),
        sa.Column("content_key", postgresql.UUID(as_uuid=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "content_key",
            name="uq_artifacts_content_key",
        ),
    )
    op.create_table(
        "crawl_plans",
        sa.Column("next_run_at", _SIGNED_INT_32, nullable=False),
        sa.Column("last_run_at", _SIGNED_INT_32, nullable=True),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("site_ai_package_id", _SIGNED_INT_32, nullable=False),
        sa.Column("apex_domain_id", _SIGNED_INT_32, nullable=True),
        sa.Column("interval_seconds", _SIGNED_INT_32, nullable=False),
        sa.Column(
            "schedule_version",
            _SIGNED_INT_32,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "last_settlement_token",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
        sa.Column("consecutive_failures", _SIGNED_INT_16, nullable=False),
        sa.Column(
            "enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("task_name", sa.String(200), nullable=False),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.CheckConstraint(
            "interval_seconds > 0",
            name="ck_crawl_plans_interval_positive",
        ),
        sa.CheckConstraint(
            "schedule_version >= 0",
            name="ck_crawl_plans_schedule_version_non_negative",
        ),
        sa.CheckConstraint(
            "consecutive_failures >= 0",
            name="ck_crawl_plans_failures_non_negative",
        ),
        sa.ForeignKeyConstraint(
            ["apex_domain_id"],
            ["apex_domains.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["site_ai_package_id"],
            ["site_ai_packages.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "site_ai_package_id",
            "apex_domain_id",
            "task_name",
            name="uq_crawl_plans_package_apex_task",
            postgresql_nulls_not_distinct=True,
        ),
    )

    op.create_table(
        "full_domains",
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("apex_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("subdomain", sa.String(255), nullable=True),
        sa.ForeignKeyConstraint(["apex_domain_id"], ["apex_domains.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "apex_domain_id",
            "subdomain",
            name="uq_full_domains_apex_subdomain",
            postgresql_nulls_not_distinct=True,
        ),
    )

    op.create_table(
        "llm_jobs",
        sa.Column("claim_expires_at", _SIGNED_INT_32, nullable=True),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("apex_domain_id", _SIGNED_INT_32, nullable=True),
        sa.Column("target_package_id", _SIGNED_INT_32, nullable=True),
        sa.Column(
            "claim_epoch",
            _SIGNED_INT_32,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("operation", _SIGNED_INT_16, nullable=False),
        sa.Column("state", _SIGNED_INT_16, nullable=False),
        sa.Column("review_instruction", sa.Text(), nullable=True),
        sa.Column("candidate_commit_oid", sa.String(64), nullable=True),
        sa.Column("claim_owner", sa.String(120), nullable=True),
        sa.Column(
            "activation_expected_current_package_id",
            _SIGNED_INT_32,
            nullable=True,
        ),
        sa.Column(
            "activation_expected_current_commit_oid",
            sa.String(64),
            nullable=True,
        ),
        sa.CheckConstraint(
            "claim_expires_at >= 0",
            name="ck_llm_jobs_claim_expires_project_second",
        ),
        sa.CheckConstraint(
            "(state = 0 OR "
            "((state = ANY (ARRAY[1, 2, 3, 4, 8])) = "
            "(candidate_commit_oid IS NOT NULL))) AND "
            "(candidate_commit_oid IS NULL OR candidate_commit_oid <> '')",
            name="ck_llm_jobs_candidate_commit_shape",
        ),
        sa.CheckConstraint(
            "((state = ANY (ARRAY[3, 4])) = "
            "(activation_expected_current_package_id IS NOT NULL)) AND "
            "((state = ANY (ARRAY[3, 4])) OR "
            "activation_expected_current_commit_oid IS NULL) AND "
            "((NOT (state = ANY (ARRAY[3, 4]))) OR "
            "((operation = 1 AND "
            "activation_expected_current_commit_oid IS NULL) OR "
            "(operation = ANY (ARRAY[2, 3, 4]) AND "
            "activation_expected_current_commit_oid IS NOT NULL))) AND "
            "(activation_expected_current_commit_oid IS NULL OR "
            "activation_expected_current_commit_oid <> '')",
            name="ck_llm_jobs_activation_journal_shape",
        ),
        sa.ForeignKeyConstraint(
            ["apex_domain_id"],
            ["apex_domains.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["target_package_id"],
            ["site_ai_packages.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_llm_jobs_apex_domain_id",
        "llm_jobs",
        ["apex_domain_id"],
        unique=False,
    )
    op.create_index(
        "ix_llm_jobs_target_package_id",
        "llm_jobs",
        ["target_package_id"],
        unique=False,
        postgresql_where=sa.text("target_package_id IS NOT NULL"),
    )

    op.create_table(
        "get_urls",
        sa.Column(
            "id",
            _SIGNED_INT_32,
            sa.Identity(cache=_HIGH_THROUGHPUT_SEQUENCE_CACHE),
            nullable=False,
        ),
        sa.Column("full_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("is_https", sa.Boolean(), nullable=False),
        sa.Column("path_digest", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "full_domain_id",
            "is_https",
            "path_digest",
            name="uq_get_urls_identity",
        ),
    )

    op.create_table(
        "get_url_states",
        sa.Column("last_processing_attempted_at", _SIGNED_INT_32, nullable=True),
        sa.Column("last_processing_success_at", _SIGNED_INT_32, nullable=True),
        sa.Column("last_fetch_attempted_at", _SIGNED_INT_32, nullable=True),
        sa.Column("last_fetch_success_at", _SIGNED_INT_32, nullable=True),
        sa.Column(
            "url_id",
            _SIGNED_INT_32,
            autoincrement=False,
            nullable=False,
        ),
        sa.Column(
            "score_version",
            _SIGNED_INT_32,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "score",
            _SIGNED_INT_16,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "topic_score",
            _SIGNED_INT_16,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("one_hop_score", _SIGNED_INT_16, nullable=True),
        sa.Column(
            "uncertainty",
            _SIGNED_INT_16,
            server_default=sa.text("100"),
            nullable=False,
        ),
        sa.Column(
            "processing_completed_count",
            _SIGNED_INT_32,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "processing_consecutive_failures",
            _SIGNED_INT_16,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("last_http_status", _SIGNED_INT_16, nullable=True),
        sa.Column("last_processing_error_kind", _SIGNED_INT_16, nullable=True),
        sa.Column("last_fetch_error_kind", _SIGNED_INT_16, nullable=True),
        sa.Column("suppression_reason", sa.String(120), nullable=True),
        sa.PrimaryKeyConstraint("url_id"),
    )

    op.create_table(
        "post_urls",
        sa.Column(
            "id",
            _SIGNED_INT_32,
            sa.Identity(cache=_HIGH_THROUGHPUT_SEQUENCE_CACHE),
            nullable=False,
        ),
        sa.Column("full_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("request_content_type_code", _SIGNED_INT_16, nullable=False),
        sa.Column("is_https", sa.Boolean(), nullable=False),
        sa.Column("path_digest", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "full_domain_id",
            "is_https",
            "path_digest",
            "request_content_type_code",
            name="uq_post_urls_identity",
        ),
    )

    op.create_table(
        "get_captures",
        sa.Column("id", _SIGNED_INT_64, autoincrement=False, nullable=False),
        sa.Column("artifact_id", _SIGNED_INT_64, nullable=False),
        sa.Column("url_id", _SIGNED_INT_32, nullable=False),
        sa.Column("content_type_code", _SIGNED_INT_16, nullable=False),
        sa.Column("http_status", _SIGNED_INT_16, nullable=True),
        sa.Column("final_url_override", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_get_captures_url_id",
        "get_captures",
        ["url_id", "id"],
        unique=False,
    )

    op.create_table(
        "post_captures",
        sa.Column("id", _SIGNED_INT_64, autoincrement=False, nullable=False),
        sa.Column("request_artifact_id", _SIGNED_INT_64, nullable=False),
        sa.Column("response_artifact_id", _SIGNED_INT_64, nullable=False),
        sa.Column("url_id", _SIGNED_INT_32, nullable=False),
        sa.Column("content_type_code", _SIGNED_INT_16, nullable=False),
        sa.Column("http_status", _SIGNED_INT_16, nullable=True),
        sa.Column("final_url_override", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_post_captures_url_id",
        "post_captures",
        ["url_id", "id"],
        unique=False,
    )
    op.create_index(
        "ix_post_captures_request_artifact_url",
        "post_captures",
        ["request_artifact_id", "url_id", "id"],
        unique=False,
    )
    op.create_table(
        "topic_page_labels",
        sa.Column(
            "created_at",
            _SIGNED_INT_32,
            server_default=_PROJECT_SECOND_NOW,
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("url_id", _SIGNED_INT_32, nullable=False),
        sa.Column("label", _SIGNED_INT_16, nullable=False),
        sa.Column("feature_blob", sa.LargeBinary(), nullable=False),
        sa.Column("confidence", _FLOAT_64, nullable=False),
        sa.Column("source_code", _SIGNED_INT_16, nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(120), nullable=True),
        sa.Column("prompt_version", sa.String(80), nullable=False),
        sa.Column("reason_codes_json", _JSONB, nullable=False),
        sa.Column("evidence_json", _JSONB, nullable=False),
        sa.CheckConstraint(
            "octet_length(feature_blob) BETWEEN 18 AND 16402",
            name="ck_topic_page_labels_feature_blob_size",
        ),
        sa.CheckConstraint(
            "confidence > 0 AND confidence <= 1",
            name="ck_topic_page_labels_confidence",
        ),
        sa.CheckConstraint(
            "length(provider) BETWEEN 1 AND 64",
            name="ck_topic_page_labels_provider_length",
        ),
        sa.CheckConstraint(
            "(source_code = 2 AND model IS NULL) OR "
            "(source_code = 1 AND length(model) BETWEEN 1 AND 120)",
            name="ck_topic_page_labels_model_provenance",
        ),
        sa.CheckConstraint(
            "length(prompt_version) BETWEEN 1 AND 80",
            name="ck_topic_page_labels_prompt_version_length",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(reason_codes_json) = 'array' AND "
            "jsonb_array_length(reason_codes_json) BETWEEN 1 AND 16 AND "
            "pg_column_size(reason_codes_json) <= 2048",
            name="ck_topic_page_labels_reason_codes",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(evidence_json) = 'array' AND "
            "jsonb_array_length(evidence_json) <= 16 AND "
            "pg_column_size(evidence_json) <= 8192",
            name="ck_topic_page_labels_evidence",
        ),
        sa.ForeignKeyConstraint(["url_id"], ["get_urls.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_topic_page_labels_url_history",
        "topic_page_labels",
        ["url_id", sa.text("created_at DESC"), sa.text("id DESC")],
        unique=False,
    )
    op.create_index(
        "ix_topic_page_labels_recent",
        "topic_page_labels",
        [sa.text("created_at DESC"), sa.text("id DESC")],
        unique=False,
    )
    op.create_index(
        "ix_topic_page_labels_url_authority",
        "topic_page_labels",
        [
            "url_id",
            sa.text("source_code DESC"),
            sa.text("created_at DESC"),
            sa.text("id DESC"),
        ],
        unique=False,
    )
