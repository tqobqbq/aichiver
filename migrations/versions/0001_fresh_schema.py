"""Create the one frozen WebArchiver baseline.

The project has no deployed predecessor schema. This revision is therefore a
complete, explicit snapshot: there are no compatibility, backfill, downgrade,
or runtime ORM-discovery paths.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_fresh_schema"
down_revision = None
branch_labels = None
depends_on = None

_BIGINT_PK = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
_JSONB = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "apex_rate_limit_windows",
        sa.Column("apex_hostname", sa.String(255), nullable=False),
        sa.Column("duration_ns", sa.BigInteger(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_cost", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "duration_ns > 0",
            name="ck_apex_rate_limit_duration_positive",
        ),
        sa.CheckConstraint(
            "used_cost >= 0",
            name="ck_apex_rate_limit_used_cost_nonnegative",
        ),
        sa.CheckConstraint(
            "window_ends_at > window_started_at",
            name="ck_apex_rate_limit_window_order",
        ),
        sa.PrimaryKeyConstraint("apex_hostname", "duration_ns"),
    )

    op.create_table(
        "artifact_files",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("written_bytes", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "content_type_codes",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_content_type_codes_name",
        "content_type_codes",
        ["name"],
        unique=True,
    )

    op.create_table(
        "human_labels",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "search_relevance",
                "capture_quality",
                "link_importance",
                name="human_label_kind",
            ),
            nullable=False,
        ),
        sa.Column("subject_kind", sa.String(32), nullable=False),
        sa.Column("subject_id", sa.BigInteger(), nullable=False),
        sa.Column("label", sa.String(32), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("reviewer", sa.String(120), nullable=True),
        sa.Column("evidence_json", _JSONB, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_human_labels_kind_subject",
        "human_labels",
        ["kind", "subject_kind", "subject_id"],
        unique=False,
    )

    op.create_table(
        "proxy_endpoints",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("proxy_url", sa.String(500), nullable=False),
        sa.Column("label", sa.String(120), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("weight", sa.Integer(), nullable=False),
        sa.Column("health", sa.String(16), nullable=False),
        sa.Column("success_count", sa.Integer(), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("proxy_url", name="uq_proxy_endpoints_url"),
    )

    op.create_table(
        "runtime_settings",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("key", sa.String(120), nullable=False),
        sa.Column("value_json", _JSONB, nullable=False),
        sa.Column("updated_by", sa.String(120), nullable=True),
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
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_runtime_settings_key"),
    )

    op.create_table(
        "scheme_codes",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_scheme_codes_name",
        "scheme_codes",
        ["name"],
        unique=True,
    )

    op.create_table(
        "site_ai_packages",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column(
            "status",
            sa.String(16),
            server_default=sa.text("'updating'"),
            nullable=False,
        ),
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
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,
    )

    op.create_table(
        "sweep_completions",
        sa.Column("round_number", _BIGINT_PK, nullable=False),
        sa.Column("url_id", _BIGINT_PK, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.PrimaryKeyConstraint("round_number", "url_id"),
    )

    op.create_table(
        "sweep_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cursor", _BIGINT_PK, nullable=False),
        sa.Column("sweep_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("round_number", _BIGINT_PK, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "topic_term_candidates",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("term", sa.String(255), nullable=False),
        sa.Column("evidence_json", _JSONB, nullable=True),
        sa.Column(
            "status",
            sa.Enum("pending", "approved", "rejected", name="topic_term_status"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "apex_domains",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("apex_hostname", sa.String(255), nullable=False),
        sa.Column("status", sa.String(50), nullable=False),
        sa.Column("seen_http", sa.Boolean(), nullable=False),
        sa.Column("seen_https", sa.Boolean(), nullable=False),
        sa.Column("crawl_count", sa.Integer(), nullable=False),
        sa.Column("success_count", sa.Integer(), nullable=False),
        sa.Column("failure_count", sa.Integer(), nullable=False),
        sa.Column(
            "site_ai_package_id",
            _BIGINT_PK,
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("pending_site_ai_package_id", _BIGINT_PK, nullable=True),
        sa.Column(
            "site_ai_package_waiting",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("notes_json", _JSONB, nullable=True),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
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
    )
    op.create_index(
        "ix_apex_domains_site_ai_package_id",
        "apex_domains",
        ["site_ai_package_id"],
        unique=False,
    )

    op.create_table(
        "artifacts",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("file_id", _BIGINT_PK, nullable=False),
        sa.Column("offset", sa.BigInteger(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("content_hash", sa.String(32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["file_id"], ["artifact_files.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "size_bytes",
            "content_hash",
            name="uq_artifacts_size_hash",
        ),
    )
    op.create_index(
        "ix_artifacts_file_offset",
        "artifacts",
        ["file_id", "offset"],
        unique=False,
    )

    op.create_table(
        "apex_credentials",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("apex_domain_id", _BIGINT_PK, nullable=False),
        sa.Column("login_url", sa.Text(), nullable=False),
        sa.Column("login_kind", sa.String(16), nullable=False),
        sa.Column("username_field", sa.String(120), nullable=True),
        sa.Column("password_field", sa.String(120), nullable=True),
        sa.Column("extra_fields_json", _JSONB, nullable=True),
        sa.Column("username_enc", sa.Text(), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=False),
        sa.Column("success_markers_json", _JSONB, nullable=True),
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
        sa.ForeignKeyConstraint(["apex_domain_id"], ["apex_domains.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("apex_domain_id", name="uq_apex_credentials_apex"),
    )

    op.create_table(
        "apex_sessions",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("apex_domain_id", _BIGINT_PK, nullable=False),
        sa.Column("cookies_json", _JSONB, nullable=True),
        sa.Column("sticky_proxy_id", _BIGINT_PK, nullable=True),
        sa.Column("auth_state", sa.String(32), nullable=False),
        sa.Column("tier_floor", sa.String(24), nullable=False),
        sa.Column("flags_json", _JSONB, nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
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
        sa.ForeignKeyConstraint(["apex_domain_id"], ["apex_domains.id"]),
        sa.ForeignKeyConstraint(["sticky_proxy_id"], ["proxy_endpoints.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("apex_domain_id", name="uq_apex_sessions_apex"),
    )

    op.create_table(
        "crawl_plans",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("apex_domain_id", _BIGINT_PK, nullable=False),
        sa.Column("entrypoint", sa.String(200), nullable=False),
        sa.Column("interval_seconds", _BIGINT_PK, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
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
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("apex_domain_id", _BIGINT_PK, nullable=False),
        sa.Column("subdomain", sa.String(255), nullable=True),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["apex_domain_id"], ["apex_domains.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_full_domains_apex_domain_id",
        "full_domains",
        ["apex_domain_id"],
        unique=False,
    )
    op.create_index(
        "uq_full_domains_apex_root",
        "full_domains",
        ["apex_domain_id"],
        unique=True,
        postgresql_where=sa.text("subdomain IS NULL"),
        sqlite_where=sa.text("subdomain IS NULL"),
    )
    op.create_index(
        "uq_full_domains_apex_subdomain",
        "full_domains",
        ["apex_domain_id", "subdomain"],
        unique=True,
        postgresql_where=sa.text("subdomain IS NOT NULL"),
        sqlite_where=sa.text("subdomain IS NOT NULL"),
    )

    op.create_table(
        "llm_jobs",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("apex_domain_id", sa.BigInteger(), nullable=True),
        sa.Column("target_package_id", sa.BigInteger(), nullable=True),
        sa.Column("operation", sa.String(24), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("review_instruction", sa.Text(), nullable=True),
        sa.Column("candidate_digest", sa.String(64), nullable=True),
        sa.Column("claim_owner", sa.String(120), nullable=True),
        sa.Column(
            "claim_epoch",
            sa.BigInteger(),
            server_default="0",
            nullable=False,
        ),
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
        sqlite_autoincrement=True,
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
    )

    op.create_table(
        "request_bodies",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("artifact_id", _BIGINT_PK, nullable=False),
        sa.Column("request_content_type_code", _BIGINT_PK, nullable=False),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"]),
        sa.ForeignKeyConstraint(
            ["request_content_type_code"],
            ["content_type_codes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "artifact_id",
            "request_content_type_code",
            name="uq_request_bodies_artifact_content_type",
        ),
    )

    op.create_table(
        "get_urls",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("full_domain_id", _BIGINT_PK, nullable=False),
        sa.Column("scheme_code", _BIGINT_PK, nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("original_url", sa.Text(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("topic_score", sa.Integer(), nullable=False),
        sa.Column("uncertainty", sa.Integer(), nullable=False),
        sa.Column("suppression_reason", sa.String(120), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_capture_id", _BIGINT_PK, nullable=True),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_error_kind", sa.String(64), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["full_domain_id"], ["full_domains.id"]),
        sa.ForeignKeyConstraint(["scheme_code"], ["scheme_codes.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "full_domain_id",
            "scheme_code",
            "path",
            name="uq_get_urls_identity",
        ),
    )

    op.create_table(
        "post_urls",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("full_domain_id", _BIGINT_PK, nullable=False),
        sa.Column("scheme_code", _BIGINT_PK, nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("request_content_type_code", _BIGINT_PK, nullable=False),
        sa.Column("original_url", sa.Text(), nullable=False),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["full_domain_id"], ["full_domains.id"]),
        sa.ForeignKeyConstraint(["scheme_code"], ["scheme_codes.id"]),
        sa.ForeignKeyConstraint(
            ["request_content_type_code"],
            ["content_type_codes.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "full_domain_id",
            "scheme_code",
            "path",
            "request_content_type_code",
            name="uq_post_urls_identity",
        ),
    )

    op.create_table(
        "get_captures",
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("url_id", _BIGINT_PK, nullable=False),
        sa.Column("artifact_id", _BIGINT_PK, nullable=True),
        sa.Column("proxy_endpoint_id", _BIGINT_PK, nullable=True),
        sa.Column(
            "trigger_type",
            sa.Enum(
                "seed",
                "recrawl",
                "plugin",
                "manual",
                name="trigger_type",
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "running",
                "completed",
                "failed",
                "challenged",
                "blocked",
                name="capture_status",
            ),
            nullable=False,
        ),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("content_type_code", _BIGINT_PK, nullable=True),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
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
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("url_id", _BIGINT_PK, nullable=False),
        sa.Column("request_body_id", _BIGINT_PK, nullable=False),
        sa.Column("response_artifact_id", _BIGINT_PK, nullable=True),
        sa.Column("proxy_endpoint_id", _BIGINT_PK, nullable=True),
        sa.Column(
            "trigger_type",
            sa.Enum(
                "seed",
                "recrawl",
                "plugin",
                "manual",
                name="trigger_type",
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "running",
                "completed",
                "failed",
                "challenged",
                "blocked",
                name="capture_status",
            ),
            nullable=False,
        ),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("content_type_code", _BIGINT_PK, nullable=True),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["url_id"], ["post_urls.id"]),
        sa.ForeignKeyConstraint(
            ["request_body_id"],
            ["request_bodies.id"],
        ),
        sa.ForeignKeyConstraint(
            ["response_artifact_id"],
            ["artifacts.id"],
        ),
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
        "ix_post_captures_request_body_url",
        "post_captures",
        ["request_body_id", "url_id"],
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
        sa.Column("id", _BIGINT_PK, nullable=False),
        sa.Column("url_id", _BIGINT_PK, nullable=False),
        sa.Column(
            "label",
            sa.Enum(
                "strong",
                "weak",
                "irrelevant",
                name="topic_page_label",
            ),
            nullable=False,
        ),
        sa.Column("reviewer", sa.String(120), nullable=True),
        sa.Column("evidence_json", _JSONB, nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["url_id"], ["get_urls.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_topic_page_labels_url_id",
        "topic_page_labels",
        ["url_id"],
        unique=False,
    )
