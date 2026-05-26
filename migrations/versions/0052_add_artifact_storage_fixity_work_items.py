"""Add artifact storage fixity work item queue."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0052_add_artifact_storage_fixity_work_items"
down_revision = "0051_add_artifact_storage_fixity_results"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_fixity_work_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("queue_key", sa.String(length=96), nullable=False),
        sa.Column("enqueue_run_id", sa.String(length=96), nullable=False),
        sa.Column("enqueue_worker_id", sa.String(length=255), nullable=True),
        sa.Column("source_profile", sa.String(length=96), nullable=False),
        sa.Column("sample_day", sa.String(length=10), nullable=True),
        sa.Column("artifact_kind", sa.String(length=16), nullable=False),
        sa.Column("artifact_id", sa.Integer(), nullable=False),
        sa.Column("expected_digest_prefix", sa.String(length=64), nullable=True),
        sa.Column("expected_content_length_bucket", sa.String(length=32), nullable=True),
        sa.Column("content_type_bucket", sa.String(length=64), nullable=True),
        sa.Column("sample_score_bucket", sa.String(length=32), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("claimed_by", sa.String(length=255), nullable=True),
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_result_status", sa.String(length=32), nullable=True),
        sa.Column("last_error_kind", sa.String(length=120), nullable=True),
        sa.Column("work_item_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("queue_key", name="uq_artifact_storage_fixity_work_items_queue_key"),
    )
    op.create_index(
        "ix_artifact_storage_fixity_work_items_ready",
        "artifact_storage_fixity_work_items",
        ["status", "next_attempt_at", "id"],
    )
    op.create_index(
        "ix_artifact_storage_fixity_work_items_artifact",
        "artifact_storage_fixity_work_items",
        ["artifact_kind", "artifact_id", "status"],
    )
    op.create_index(
        "ix_artifact_storage_fixity_work_items_digest",
        "artifact_storage_fixity_work_items",
        ["expected_digest_prefix", "sample_day"],
    )
    op.create_index(
        "ix_artifact_storage_fixity_work_items_claim",
        "artifact_storage_fixity_work_items",
        ["claim_token_hash", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_artifact_storage_fixity_work_items_claim", table_name="artifact_storage_fixity_work_items")
    op.drop_index("ix_artifact_storage_fixity_work_items_digest", table_name="artifact_storage_fixity_work_items")
    op.drop_index("ix_artifact_storage_fixity_work_items_artifact", table_name="artifact_storage_fixity_work_items")
    op.drop_index("ix_artifact_storage_fixity_work_items_ready", table_name="artifact_storage_fixity_work_items")
    op.drop_table("artifact_storage_fixity_work_items")
