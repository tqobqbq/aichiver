"""Add generated site crawler selector patch artifacts."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0071_add_generated_site_crawler_selector_patch_artifacts"
down_revision = "0070_add_generated_site_crawler_selector_materialization_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_selector_patch_artifacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("patch_artifact_key", sa.String(length=160), nullable=False),
        sa.Column(
            "materialization_request_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_selector_materialization_requests.id"),
            nullable=False,
        ),
        sa.Column(
            "proposal_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_selector_update_proposals.id"),
            nullable=False,
        ),
        sa.Column(
            "approval_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_selector_repair_approvals.id"),
            nullable=False,
        ),
        sa.Column(
            "trial_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_selector_repair_trials.id"),
            nullable=False,
        ),
        sa.Column("request_id", sa.Integer(), sa.ForeignKey("generated_crawler_automation_requests.id"), nullable=False),
        sa.Column("site_crawler_id", sa.Integer(), sa.ForeignKey("generated_site_crawlers.id"), nullable=True),
        sa.Column("generated_run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=True),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=True),
        sa.Column("patch_status", sa.String(length=64), nullable=False),
        sa.Column("materialization_kind", sa.String(length=64), nullable=False),
        sa.Column("patch_storage_key", sa.String(length=1024), nullable=False),
        sa.Column("patch_digest", sa.String(length=160), nullable=False),
        sa.Column("patch_size_bytes", sa.Integer(), nullable=False),
        sa.Column("patch_content_type", sa.String(length=120), nullable=False),
        sa.Column("patch_schema_version", sa.String(length=96), nullable=False),
        sa.Column("field_name_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("selector_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("patch_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("verification_status", sa.String(length=64), nullable=False, server_default="unverified"),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("application_status", sa.String(length=64), nullable=False, server_default="not_applied"),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("application_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("post_apply_trial_status", sa.String(length=64), nullable=False, server_default="not_trialed"),
        sa.Column("post_apply_trialed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("post_apply_trial_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("post_apply_source_trial_status", sa.String(length=64), nullable=False, server_default="not_trialed"),
        sa.Column("post_apply_source_trialed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("post_apply_source_trial_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("post_apply_live_trial_status", sa.String(length=64), nullable=False, server_default="not_trialed"),
        sa.Column("post_apply_live_trialed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("post_apply_live_trial_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("promotion_status", sa.String(length=64), nullable=False, server_default="not_reviewed"),
        sa.Column("promotion_reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("promotion_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("rollback_status", sa.String(length=64), nullable=False, server_default="not_rolled_back"),
        sa.Column("rolled_back_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rollback_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("patch_artifact_key", name="uq_generated_site_crawler_selector_patch_artifacts_key"),
    )
    op.create_index(
        "ix_generated_site_crawler_selector_patch_artifacts_request",
        "generated_site_crawler_selector_patch_artifacts",
        ["materialization_request_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_patch_artifacts_crawler_status",
        "generated_site_crawler_selector_patch_artifacts",
        ["site_crawler_id", "patch_status", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_patch_artifacts_field_selector",
        "generated_site_crawler_selector_patch_artifacts",
        ["field_name_hash_prefix", "selector_hash_prefix"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_selector_patch_artifacts_field_selector",
        table_name="generated_site_crawler_selector_patch_artifacts",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_patch_artifacts_crawler_status",
        table_name="generated_site_crawler_selector_patch_artifacts",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_patch_artifacts_request",
        table_name="generated_site_crawler_selector_patch_artifacts",
    )
    op.drop_table("generated_site_crawler_selector_patch_artifacts")
