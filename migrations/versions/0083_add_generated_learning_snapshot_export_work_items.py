"""Add generated learning snapshot export work items."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0083_add_generated_learning_snapshot_export_work_items"
down_revision = "0082_add_generated_learning_snapshot_manifests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_learning_snapshot_export_work_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("work_item_key", sa.String(length=160), nullable=False),
        sa.Column("manifest_id", sa.Integer(), nullable=True),
        sa.Column("snapshot_id", sa.String(length=96), nullable=False),
        sa.Column("export_window", sa.String(length=64), nullable=False),
        sa.Column("shard_id", sa.Integer(), nullable=False),
        sa.Column("export_kind", sa.String(length=64), nullable=False),
        sa.Column("export_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("priority_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("evidence_schema_version", sa.String(length=96), nullable=False),
        sa.Column("producer_version", sa.String(length=96), nullable=False),
        sa.Column("manifest_run_key_hash_prefix", sa.String(length=32), nullable=False),
        sa.Column("manifest_digest_prefix", sa.String(length=32), nullable=False),
        sa.Column("content_digest_prefix", sa.String(length=32), nullable=True),
        sa.Column("source_run_watermark", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("source_label_watermark", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("training_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("holdout_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("labeled_holdout_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("byte_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("work_item_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("work_item_key", name="uq_generated_learning_snapshot_export_work_items_key"),
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_work_items_status_priority",
        "generated_learning_snapshot_export_work_items",
        ["export_status", "priority_score", "created_at"],
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_work_items_snapshot_status",
        "generated_learning_snapshot_export_work_items",
        ["snapshot_id", "export_window", "export_status", "created_at"],
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_work_items_manifest_digest",
        "generated_learning_snapshot_export_work_items",
        ["manifest_digest_prefix", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_learning_snapshot_export_work_items_manifest_digest",
        table_name="generated_learning_snapshot_export_work_items",
    )
    op.drop_index(
        "ix_generated_learning_snapshot_export_work_items_snapshot_status",
        table_name="generated_learning_snapshot_export_work_items",
    )
    op.drop_index(
        "ix_generated_learning_snapshot_export_work_items_status_priority",
        table_name="generated_learning_snapshot_export_work_items",
    )
    op.drop_table("generated_learning_snapshot_export_work_items")
