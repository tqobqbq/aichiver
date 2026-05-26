"""Add generated learning snapshot manifest ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0082_add_generated_learning_snapshot_manifests"
down_revision = "0081_add_generated_learning_sample_labels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_learning_snapshot_manifests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("manifest_run_key", sa.String(length=160), nullable=False),
        sa.Column("snapshot_id", sa.String(length=96), nullable=False),
        sa.Column("export_window", sa.String(length=64), nullable=False),
        sa.Column("shard_id", sa.Integer(), nullable=False),
        sa.Column("evidence_schema_version", sa.String(length=96), nullable=False),
        sa.Column("producer_version", sa.String(length=96), nullable=False),
        sa.Column("manifest_status", sa.String(length=32), nullable=False, server_default="recorded"),
        sa.Column("source_run_watermark", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("source_label_watermark", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("training_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("holdout_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("labeled_holdout_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("byte_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("manifest_digest_prefix", sa.String(length=32), nullable=False),
        sa.Column("content_digest_prefix", sa.String(length=32), nullable=True),
        sa.Column("input_profile_digest_prefix", sa.String(length=32), nullable=True),
        sa.Column("manifest_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("manifest_run_key", name="uq_generated_learning_snapshot_manifests_key"),
    )
    op.create_index(
        "ix_generated_learning_snapshot_manifests_snapshot_window",
        "generated_learning_snapshot_manifests",
        ["snapshot_id", "export_window", "shard_id"],
    )
    op.create_index(
        "ix_generated_learning_snapshot_manifests_status_created",
        "generated_learning_snapshot_manifests",
        ["manifest_status", "created_at"],
    )
    op.create_index(
        "ix_generated_learning_snapshot_manifests_digest_created",
        "generated_learning_snapshot_manifests",
        ["manifest_digest_prefix", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_learning_snapshot_manifests_digest_created",
        table_name="generated_learning_snapshot_manifests",
    )
    op.drop_index(
        "ix_generated_learning_snapshot_manifests_status_created",
        table_name="generated_learning_snapshot_manifests",
    )
    op.drop_index(
        "ix_generated_learning_snapshot_manifests_snapshot_window",
        table_name="generated_learning_snapshot_manifests",
    )
    op.drop_table("generated_learning_snapshot_manifests")
