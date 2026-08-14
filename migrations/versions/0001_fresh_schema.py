"""Create the one frozen WebArchiver baseline.

The project has no deployed predecessor schema. This revision is therefore a
complete, explicit PostgreSQL 15+ snapshot: there are no compatibility,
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
_JSONB = postgresql.JSONB()


def upgrade() -> None:
    # Heap columns are ordered by PostgreSQL alignment: 8-byte, 4-byte,
    # 2-byte, boolean, then varlena. Constraint/index key order is independent.
    op.create_table(
        "apex_rate_limit_windows",
        sa.Column("duration_ns", _SIGNED_INT_64, nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_cost", _SIGNED_INT_32, nullable=False),
        sa.Column("apex_hostname", sa.String(255), nullable=False),
        sa.CheckConstraint(
            "duration_ns > 0",
            name="ck_apex_rate_limit_duration_positive",
        ),
        sa.CheckConstraint(
            "window_ends_at > window_started_at",
            name="ck_apex_rate_limit_window_order",
        ),
        sa.PrimaryKeyConstraint("apex_hostname", "duration_ns"),
    )

    op.create_table(
        "artifact_files",
        sa.Column("written_bytes", _SIGNED_INT_64, nullable=False),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "content_type_codes",
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("name", sa.Text(collation="C"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_content_type_codes_name"),
    )

    op.create_table(
        "human_labels",
        sa.Column("subject_id", _SIGNED_INT_64, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("subject_kind", _SIGNED_INT_16, nullable=False),
        sa.Column("judgment", _SIGNED_INT_16, nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("reviewer", sa.String(120), nullable=True),
        sa.Column("evidence_json", _JSONB, nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_human_labels_subject_judgment_history",
        "human_labels",
        ["subject_kind", "judgment", "subject_id", sa.text("id DESC")],
        unique=False,
    )

    op.create_table(
        "proxy_endpoints",
        sa.Column("success_count", _SIGNED_INT_64, nullable=False),
        sa.Column("failure_count", _SIGNED_INT_64, nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("weight", _SIGNED_INT_16, nullable=False),
        sa.Column(
            "health",
            _SIGNED_INT_16,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("proxy_url", sa.String(500), nullable=False),
        sa.Column("label", sa.String(120), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("proxy_url", name="uq_proxy_endpoints_url"),
    )

    op.create_table(
        "runtime_settings",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("value_json", _JSONB, nullable=False),
        sa.Column("updated_by", sa.String(120), nullable=True),
        sa.PrimaryKeyConstraint("key"),
    )

    op.create_table(
        "site_ai_packages",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "sweep_completions",
        sa.Column(
            "url_id",
            _SIGNED_INT_32,
            autoincrement=False,
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("url_id"),
    )

    op.create_table(
        "sweep_state",
        sa.Column("sweep_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cursor", _SIGNED_INT_32, nullable=False),
        sa.Column("round_number", _SIGNED_INT_32, nullable=False),
        sa.Column("id", _SIGNED_INT_16, autoincrement=False, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "topic_term_candidates",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("is_approved", sa.Boolean(), nullable=True),
        sa.Column("term", sa.String(255), nullable=False),
        sa.Column("evidence_json", _JSONB, nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("term", name="uq_topic_term_candidates_term"),
    )

    op.create_table(
        "apex_domains",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("crawl_count", _SIGNED_INT_32, nullable=False),
        sa.Column("success_count", _SIGNED_INT_32, nullable=False),
        sa.Column("failure_count", _SIGNED_INT_32, nullable=False),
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
        sa.Column("seen_http", sa.Boolean(), nullable=False),
        sa.Column("seen_https", sa.Boolean(), nullable=False),
        sa.Column(
            "site_ai_package_waiting",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("apex_hostname", sa.String(255), nullable=False),
        sa.Column("notes_json", _JSONB, nullable=True),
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
        "artifacts",
        sa.Column("id", _SIGNED_INT_64, nullable=False),
        sa.Column("offset", _SIGNED_INT_64, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("file_id", _SIGNED_INT_32, nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("content_key", postgresql.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(["file_id"], ["artifact_files.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "content_key",
            name="uq_artifacts_content_key",
        ),
    )
    op.create_table(
        "apex_credentials",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("apex_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column(
            "browser_login",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("login_url", sa.Text(), nullable=False),
        sa.Column("username_field", sa.String(120), nullable=True),
        sa.Column("password_field", sa.String(120), nullable=True),
        sa.Column("extra_fields_json", _JSONB, nullable=True),
        sa.Column("username_enc", sa.Text(), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=False),
        sa.Column("success_markers_json", _JSONB, nullable=True),
        sa.ForeignKeyConstraint(["apex_domain_id"], ["apex_domains.id"]),
        sa.PrimaryKeyConstraint("apex_domain_id"),
    )

    op.create_table(
        "apex_sessions",
        sa.Column("cookies_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("apex_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("sticky_proxy_id", _SIGNED_INT_32, nullable=True),
        sa.Column("login_succeeded", sa.Boolean(), nullable=True),
        sa.Column(
            "browser_floor",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("cookies_json", _JSONB, nullable=True),
        sa.Column("flags_json", _JSONB, nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["apex_domain_id"], ["apex_domains.id"]),
        sa.ForeignKeyConstraint(["sticky_proxy_id"], ["proxy_endpoints.id"]),
        sa.PrimaryKeyConstraint("apex_domain_id"),
    )

    op.create_table(
        "crawl_plans",
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("apex_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("interval_seconds", _SIGNED_INT_32, nullable=True),
        sa.Column(
            "status",
            _SIGNED_INT_16,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("consecutive_failures", _SIGNED_INT_16, nullable=False),
        sa.Column("entrypoint", sa.String(200), nullable=False),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.ForeignKeyConstraint(
            ["apex_domain_id"],
            ["apex_domains.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "apex_domain_id",
            "entrypoint",
            name="uq_crawl_plans_entry",
        ),
    )

    op.create_table(
        "full_domains",
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("apex_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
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
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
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
        sa.Column("candidate_digest", sa.String(64), nullable=True),
        sa.Column("claim_owner", sa.String(120), nullable=True),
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
        sa.Column("last_capture_id", _SIGNED_INT_64, nullable=True),
        sa.Column("last_attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("full_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("score", _SIGNED_INT_16, nullable=False),
        sa.Column("topic_score", _SIGNED_INT_16, nullable=False),
        sa.Column("uncertainty", _SIGNED_INT_16, nullable=False),
        sa.Column("consecutive_failures", _SIGNED_INT_16, nullable=False),
        sa.Column("last_http_status", _SIGNED_INT_16, nullable=True),
        sa.Column("is_https", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("path_digest", sa.LargeBinary(length=32), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("original_url", sa.Text(), nullable=False),
        sa.Column("suppression_reason", sa.String(120), nullable=True),
        sa.Column("last_error_kind", sa.String(64), nullable=True),
        sa.ForeignKeyConstraint(["full_domain_id"], ["full_domains.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "full_domain_id",
            "is_https",
            "path_digest",
            name="uq_get_urls_identity",
        ),
    )

    op.create_table(
        "post_urls",
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("full_domain_id", _SIGNED_INT_32, nullable=False),
        sa.Column("request_content_type_code", _SIGNED_INT_32, nullable=False),
        sa.Column("is_https", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("path_digest", sa.LargeBinary(length=32), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("original_url", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["full_domain_id"], ["full_domains.id"]),
        sa.ForeignKeyConstraint(
            ["request_content_type_code"],
            ["content_type_codes.id"],
        ),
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
        sa.Column("id", _SIGNED_INT_64, nullable=False),
        sa.Column("artifact_id", _SIGNED_INT_64, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("url_id", _SIGNED_INT_32, nullable=False),
        sa.Column("proxy_endpoint_id", _SIGNED_INT_32, nullable=True),
        sa.Column("content_type_code", _SIGNED_INT_32, nullable=False),
        sa.Column("http_status", _SIGNED_INT_16, nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("final_url_override", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["url_id"], ["get_urls.id"]),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"]),
        sa.ForeignKeyConstraint(
            ["proxy_endpoint_id"],
            ["proxy_endpoints.id"],
        ),
        sa.ForeignKeyConstraint(
            ["content_type_code"],
            ["content_type_codes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_get_captures_artifact_id_id",
        "get_captures",
        ["artifact_id", "id"],
        unique=False,
    )
    op.create_index(
        "ix_get_captures_url_id",
        "get_captures",
        ["url_id"],
        unique=False,
    )

    op.create_table(
        "post_captures",
        sa.Column("id", _SIGNED_INT_64, nullable=False),
        sa.Column("request_artifact_id", _SIGNED_INT_64, nullable=False),
        sa.Column("response_artifact_id", _SIGNED_INT_64, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("url_id", _SIGNED_INT_32, nullable=False),
        sa.Column("proxy_endpoint_id", _SIGNED_INT_32, nullable=True),
        sa.Column("content_type_code", _SIGNED_INT_32, nullable=False),
        sa.Column("http_status", _SIGNED_INT_16, nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("final_url_override", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["url_id"], ["post_urls.id"]),
        sa.ForeignKeyConstraint(["request_artifact_id"], ["artifacts.id"]),
        sa.ForeignKeyConstraint(["response_artifact_id"], ["artifacts.id"]),
        sa.ForeignKeyConstraint(
            ["proxy_endpoint_id"],
            ["proxy_endpoints.id"],
        ),
        sa.ForeignKeyConstraint(
            ["content_type_code"],
            ["content_type_codes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_post_captures_request_artifact_url",
        "post_captures",
        ["request_artifact_id", "url_id"],
        unique=False,
    )
    op.create_index(
        "ix_post_captures_response_artifact_id_id",
        "post_captures",
        ["response_artifact_id", "id"],
        unique=False,
    )
    op.create_index(
        "ix_post_captures_url_id",
        "post_captures",
        ["url_id"],
        unique=False,
    )

    op.create_table(
        "topic_page_labels",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("id", _SIGNED_INT_32, nullable=False),
        sa.Column("url_id", _SIGNED_INT_32, nullable=False),
        sa.Column("label", _SIGNED_INT_16, nullable=False),
        sa.Column("reviewer", sa.String(120), nullable=True),
        sa.Column("evidence_json", _JSONB, nullable=True),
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
