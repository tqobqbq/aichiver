"""Add frontier attempt cold export manifest ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0056_add_frontier_attempt_cold_export_manifests"
down_revision = "0055_add_search_index_work_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_attempt_cold_export_manifests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("export_key", sa.String(length=160), nullable=False),
        sa.Column("partition_key", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="manifest_recorded"),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("min_attempt_id", sa.Integer(), nullable=True),
        sa.Column("max_attempt_id", sa.Integer(), nullable=True),
        sa.Column("min_finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("max_finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cutoff_before", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_watermark_finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("manifest_digest_prefix", sa.String(length=16), nullable=False),
        sa.Column("manifest_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("export_key", name="uq_frontier_attempt_cold_export_manifests_export_key"),
    )
    op.create_index(
        "ix_frontier_attempt_cold_export_manifests_status_created",
        "frontier_attempt_cold_export_manifests",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_frontier_attempt_cold_export_manifests_partition_watermark",
        "frontier_attempt_cold_export_manifests",
        ["partition_key", "source_watermark_finished_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_frontier_attempt_cold_export_manifests_partition_watermark",
        table_name="frontier_attempt_cold_export_manifests",
    )
    op.drop_index(
        "ix_frontier_attempt_cold_export_manifests_status_created",
        table_name="frontier_attempt_cold_export_manifests",
    )
    op.drop_table("frontier_attempt_cold_export_manifests")
